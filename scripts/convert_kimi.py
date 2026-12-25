"""Квантует Kimi K3.1 Pro (сборка it-academy, MXFP4) в 2-битную прямо на маках кластера.

Эксперты: 2 бита (down_proj группами по 32, gate_proj и up_proj по 128), остальные
матрицы: 8 бит. Индексер DSA, нормы, свёртки и мелкие тензоры остаются как есть.

Каждый мак квантует те исходные файлы, которые у него уже лежат. Потом finalize собирает
из них одну модель для EXO, а нужные части между маками EXO передаёт сам.
Запускать Python из окружения EXO и от его пользователя:

    python convert_kimi.py convert                    # на каждом маке
    python convert_kimi.py finalize report-*.json     # на каждом маке, с отчётами всех
"""

import argparse
import hashlib
import json
import os
import re
import time
from pathlib import Path

import mlx.core as mx
import tomlkit
from exo.download import slices, store
from exo.download.hub import RepoFile
from exo.shared.constants import EXO_CUSTOM_MODEL_CARDS_DIR
from exo.shared.types.common import ModelId

SOURCE = ModelId("it-academy/Kimi-K3.1-Pro-MLX")
TARGET = ModelId("local/Kimi-K3.1-Pro-MLX-2bit")
# Вместо коммита HF: одинаковый на всех маках, менять вместе с рецептом квантования
COMMIT = hashlib.sha1(b"kimi-k3.1-pro-2bit-v1").hexdigest()
INDEX = "model.safetensors.index.json"
REPORT = Path("/tmp/kimi-report.json")
# Сколько экспертов квантуется за раз
CHUNK = 64

_LAYER = r"language_model\.model\.layers\.\d+\."
EXPERT = re.compile(_LAYER + r"mlp\.switch_mlp\.(?:gate|up|down)_proj\.weight")
EIGHT_BIT = re.compile(
    r"language_model\.(?:model\.embed_tokens|lm_head)\.weight|"
    + _LAYER
    + r"(?:self_attn\.(?:qkv_proj|f_a_proj|f_b_proj|b_proj|g_proj|o_proj|q_a_proj"
    r"|q_b_proj|kv_a_proj_with_mqa)"
    r"|mlp\.(?:gate|routed_expert_down_proj|routed_expert_up_proj"
    r"|(?:shared_experts\.)?(?:gate_proj|up_proj|down_proj)))\.weight"
)
# down_proj плотного нулевого слоя: 352 входа на долю EXO, не кратно 64
DENSE_DOWN = re.compile(_LAYER + r"mlp\.down_proj\.weight")


def recipe(name: str) -> tuple[int, int] | None:
    """(биты, группа) для веса, None, если он остаётся как есть."""
    if EXPERT.fullmatch(name):
        return 2, 32 if name.endswith("down_proj.weight") else 128
    if EIGHT_BIT.fullmatch(name):
        return 8, 32 if DENSE_DOWN.fullmatch(name) else 64
    return None


def two_bit(weight: mx.array, group: int) -> tuple[mx.array, mx.array, mx.array]:
    """Аффинные 2 бита в формате MLX. Диапазон группы пробуется целиком и суженным,
    берётся вариант с наименьшей квадратичной ошибкой: один выброс не растягивает шкалу."""
    shape = weight.shape
    values = weight.reshape(*shape[:-1], -1, group)
    low, high = values.min(-1, keepdims=True), values.max(-1, keepdims=True)
    middle, half = (low + high) / 2, (high - low) / 2
    best: tuple[mx.array, ...] = ()
    for keep in (1.0, 0.95, 0.9, 0.85, 0.8, 0.75):
        scale = (2 * keep * half / 3).astype(mx.bfloat16)
        bias = (middle - keep * half).astype(mx.bfloat16)
        step, zero = scale.astype(mx.float32), bias.astype(mx.float32)
        code = mx.clip(mx.round((values - zero) / mx.where(step == 0, 1, step)), 0, 3)
        error = mx.square(code * step + zero - values).sum(-1, keepdims=True)
        found = (error, code, scale, bias)
        if best:
            found = tuple(
                mx.where(error < best[0], new, old) for new, old in zip(found, best)
            )
        best = found
        mx.eval(*best)
    _, code, scale, bias = best
    # 16 чисел в uint32, первое в младших битах
    code = code.astype(mx.uint32).reshape(*shape[:-1], -1, 16)
    packed = (code << mx.arange(0, 32, 2, dtype=mx.uint32)).sum(-1).astype(mx.uint32)
    return packed, scale.squeeze(-1), bias.squeeze(-1)


def squared_error(original: mx.array, quantized: tuple, bits: int, group: int) -> float:
    restored = mx.dequantize(*quantized, group_size=group, bits=bits)
    return mx.square(restored.astype(mx.float32) - original).sum().item()


def experts(packed: mx.array, scales: mx.array, group: int) -> tuple[tuple, float]:
    """MXFP4 экспертов в 2 бита, по CHUNK экспертов. Веса и относительная ошибка."""
    parts: list[tuple[mx.array, ...]] = []
    error = total = 0.0
    for start in range(0, packed.shape[0], CHUNK):
        original = mx.dequantize(
            packed[start : start + CHUNK],
            scales[start : start + CHUNK],
            group_size=32,
            bits=4,
            mode="mxfp4",
        ).astype(mx.float32)
        quantized = two_bit(original, group)
        mx.eval(*quantized)
        # Восстанавливает сам MLX: заодно это проверка упаковки
        chunk_error = squared_error(original, quantized, 2, group)
        if start == 0:
            plain = mx.quantize(original.astype(mx.bfloat16), group_size=group, bits=2)
            if chunk_error > 1.01 * squared_error(original, plain, 2, group):
                raise SystemExit("2-битная упаковка хуже штатной MLX: ошибка в скрипте")
        error += chunk_error
        total += mx.square(original).sum().item()
        parts.append(quantized)
        mx.clear_cache()
    joined = tuple(mx.concatenate([part[i] for part in parts]) for i in range(3))
    mx.eval(*joined)
    return joined, (error / total) ** 0.5


def convert_file(
    source: Path, name: str, weight_map: dict[str, str], output: Path
) -> tuple[list[str], int, dict[str, float]]:
    """Пишет output. Имена тензоров, их объём в байтах и худшие ошибки по битам."""
    result: dict[str, mx.array] = {}
    worst: dict[str, float] = {}
    for key, tensor in mx.load(str(source / name)).items():
        if key.endswith(".scales"):
            continue  # шкалы экспертов, берутся вместе с весом
        chosen = recipe(key)
        if chosen is None:
            result[key] = tensor
            continue
        bits, group = chosen
        base = key.removesuffix(".weight")
        if bits == 2:
            partner = weight_map[base + ".scales"]
            if not (source / partner).is_file():
                raise SystemExit(f"Для {name} нужен {partner}, а на этом маке его нет")
            scales = mx.load(str(source / partner))[base + ".scales"]
            quantized, error = experts(tensor, scales, group)
        else:
            quantized = mx.quantize(tensor, group_size=group, bits=bits)
            mx.eval(*quantized)
            original = tensor.astype(mx.float32)
            total = mx.square(original).sum().item()
            error = (squared_error(original, quantized, bits, group) / total) ** 0.5
        label = f"{bits} бит"
        worst[label] = max(error, worst.get(label, 0.0))
        result[key], result[base + ".scales"], result[base + ".biases"] = quantized
        mx.clear_cache()
    mx.save_safetensors(str(output), result, metadata={"format": "mlx"})
    return sorted(result), sum(t.nbytes for t in result.values()), worst


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(16 << 20):
            digest.update(block)
    return digest.hexdigest()


def read_source() -> tuple[Path, store.Manifest, dict[str, str]]:
    source = store.default_dir() / SOURCE.normalize()
    manifest = store.read_manifest(source)
    if manifest is None:
        raise SystemExit(f"Нет {source / store.MANIFEST}")
    weight_map = json.loads((source / INDEX).read_text())["weight_map"]
    return source, manifest, weight_map


def convert(only: list[str]) -> None:
    source, manifest, weight_map = read_source()
    sizes = {file.path: file.size for file in manifest.files}
    names = sorted(set(weight_map.values()))
    here = [n for n in names if store.file_size(source / n) == sizes[n]]
    if only:
        if missing := sorted(set(only) - set(here)):
            raise SystemExit(f"Этих файлов здесь нет: {missing}")
        here = only
    target = store.default_dir() / TARGET.normalize()
    work = target / ".convert"
    work.mkdir(parents=True, exist_ok=True)
    print(f"Файлов к конвертации на этом маке: {len(here)}", flush=True)

    report: dict[str, dict[str, object]] = {}
    for number, name in enumerate(here, 1):
        record = work / (name + ".json")
        done = json.loads(record.read_text()) if record.is_file() else None
        if done and store.file_size(target / name) == done["size"]:
            report[name] = done
            print(f"{number}/{len(here)} {name}: уже готов", flush=True)
            continue
        started = time.monotonic()
        temporary = work / ("tmp-" + name)
        tensors, nbytes, worst = convert_file(source, name, weight_map, temporary)
        done = {
            "size": temporary.stat().st_size,
            "sha256": sha256_of(temporary),
            "bytes": nbytes,
            "tensors": tensors,
        }
        os.replace(temporary, target / name)
        record.write_text(json.dumps(done))
        report[name] = done
        errors = ", ".join(f"ошибка {k}: {v:.3f}" for k, v in sorted(worst.items()))
        print(
            f"{number}/{len(here)} {name}: {done['size'] / 1e9:.2f} ГБ "
            f"за {time.monotonic() - started:.0f} с. {errors}",
            flush=True,
        )

    if not only:
        REPORT.write_text(json.dumps(report))
        REPORT.chmod(0o644)
        print(f"ГОТОВО, отчёт в {REPORT}", flush=True)


def finalize(reports: list[Path]) -> None:
    source, old, weight_map = read_source()
    target = store.default_dir() / TARGET.normalize()
    expected = set(weight_map.values())

    files: dict[str, dict] = {}
    for path in reports:
        files.update(json.loads(path.read_text()))
    if missing := sorted(expected - files.keys()):
        raise SystemExit(f"Не сконвертировано файлов: {len(missing)}, например {missing[:3]}")
    for name, file in files.items():
        if store.file_size(target / name) not in (None, file["size"]):
            raise SystemExit(f"{name} здесь другого размера, чем в отчёте")

    new_map = {t: name for name, file in files.items() for t in file["tensors"]}
    total = sum(file["bytes"] for file in files.values())
    index = {"metadata": {"total_size": total}, "weight_map": dict(sorted(new_map.items()))}

    quantization: dict[str, object] = {"group_size": 64, "bits": 8, "mode": "affine"}
    for name in sorted(new_map):
        if chosen := recipe(name):
            bits, group = chosen
            quantization[name.removesuffix(".weight")] = {
                "group_size": group,
                "bits": bits,
                "mode": "affine",
            }
    config = json.loads((source / "config.json").read_text())
    config["quantization"] = config["quantization_config"] = quantization

    target.mkdir(parents=True, exist_ok=True)
    (target / "config.json").write_text(json.dumps(config, indent=2))
    (target / INDEX).write_text(json.dumps(index))

    # Всё, кроме весов, одинаково с исходной моделью: жёсткие ссылки, места не занимают
    others = [f for f in old.files if f.path not in expected | {"config.json", INDEX}]
    for file in others:
        link = target / file.path
        if not link.is_file():
            link.parent.mkdir(parents=True, exist_ok=True)
            os.link(source / file.path, link)

    listed = others + [
        RepoFile(path=name, size=file["size"], sha256=file["sha256"])
        for name, file in sorted(files.items())
    ]
    for path in ("config.json", INDEX):
        listed.append(
            RepoFile(
                path=path,
                size=(target / path).stat().st_size,
                sha256=sha256_of(target / path),
            )
        )

    # Проверка, что EXO сможет разрезать то, что лежит на этом маке
    units = [96 // len(reports)] * len(reports)
    local = [target / name for name in files if (target / name).is_file()]
    for rank in range(len(units)):
        part = slices.layout("kimi_k31", units, rank)
        assert part is not None
        if slices.split_files(target, listed, part.table) is None:
            raise SystemExit("EXO не знает, как резать часть тензоров")
        for path in local:
            slices.plan_cutting(path, part)

    store.write_manifest(
        target, store.Manifest(repo=str(TARGET), commit=COMMIT, files=listed)
    )

    cards = Path(str(EXO_CUSTOM_MODEL_CARDS_DIR))
    card = tomlkit.loads((cards / f"{SOURCE.normalize()}.toml").read_text())
    card["model_id"] = str(TARGET)
    card["storage_size"] = {"in_bytes": total}
    card["quantization"] = "2bit"
    card.pop("memory_size", None)
    if "vision" in card:
        card["vision"]["weights_repo"] = str(TARGET)
    (cards / f"{TARGET.normalize()}.toml").write_text(tomlkit.dumps(card))

    print(f"Модель {TARGET}: {total / 1e9:.1f} ГБ, здесь файлов с весами: {len(local)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    converting = commands.add_parser("convert")
    converting.add_argument("--only", nargs="+", default=[], help="только эти файлы")
    finalizing = commands.add_parser("finalize")
    finalizing.add_argument("reports", nargs="+", type=Path)
    args = parser.parse_args()
    if args.command == "convert":
        convert(args.only)
    else:
        finalize(args.reports)


if __name__ == "__main__":
    main()
