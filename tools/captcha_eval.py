"""Замер точности решателя на сохранённых капчах.

Правильный ответ берётся из имени файла: `AB12.png` → `AB12`,
`AB12_01.png` → тоже `AB12`. Годятся и сохранённые страницы: картинка
достаётся из `data:image` внутри HTML. Картинка по внешней ссылке без сети
не проверяется и честно помечается пропущенной.

Запуск:

    python tools/captcha_eval.py               # папка inbox/captcha
    python tools/captcha_eval.py --solver local --json
"""

import argparse
import asyncio
import base64
import json
import pathlib
import re
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from parser.captcha import Challenge, build_solver  # noqa: E402
from parser.config import load_config  # noqa: E402

DATA_IMAGE_RE = re.compile(r'<img[^>]+src="data:image/[a-z]+;base64,([^"]+)"', re.IGNORECASE)
REMOTE_IMAGE_RE = re.compile(r'<img[^>]+src="(https?://[^"]*captch[^"]*)"', re.IGNORECASE)
EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".html", ".htm"}
PAGE_EXTENSIONS = {".html", ".htm"}


def label_of(stem: str) -> str:
    """`AB12_01` → `AB12`: серия одного кода не должна ломать замер."""
    return stem.split("_")[0].split("-")[0].strip()


def load_samples(folder: pathlib.Path) -> tuple[list[dict], list[dict]]:
    samples: list[dict] = []
    skipped: list[dict] = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix.lower() not in EXTENSIONS:
            continue
        if path.suffix.lower() in PAGE_EXTENSIONS:
            html = path.read_text(encoding="utf-8", errors="replace")
            found = DATA_IMAGE_RE.search(html)
            if found is None:
                reason = "картинка по ссылке" if REMOTE_IMAGE_RE.search(html) else "картинки нет"
                skipped.append({"file": path.name, "reason": reason})
                continue
            try:
                payload = base64.b64decode(found.group(1))
            except (ValueError, TypeError):
                skipped.append({"file": path.name, "reason": "битый base64"})
                continue
        else:
            payload = path.read_bytes()
        samples.append({"file": path.name, "expected": label_of(path.stem), "image": payload})
    return samples, skipped


def distance(left: str, right: str) -> int:
    """Расстояние Левенштейна: сколько символов не совпало."""
    if left == right:
        return 0
    if not left or not right:
        return len(left) or len(right)
    previous = list(range(len(right) + 1))
    for i, lch in enumerate(left, 1):
        current = [i]
        for j, rch in enumerate(right, 1):
            current.append(
                min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (lch != rch))
            )
        previous = current
    return previous[-1]


async def evaluate(samples: list[dict], solvers: list, timeout_sec: float = 60.0) -> list[dict]:
    rows: list[dict] = []
    for sample in samples:
        challenge = Challenge(
            "image",
            "https://captcha.local/",
            image_b64=base64.b64encode(sample["image"]).decode("ascii"),
        )
        row = {
            "file": sample["file"],
            "expected": sample["expected"],
            "token": None,
            "solver": None,
            "confidence": None,
            "error": None,
        }
        started = time.perf_counter()
        for solver in solvers:
            if not solver.supports(challenge):
                continue
            try:
                solution = await asyncio.wait_for(solver.solve(challenge), timeout=timeout_sec)
            except Exception as exc:  # решатель мог упасть по любой причине
                row["error"] = str(exc)
                continue
            row.update(
                token=solution.token,
                solver=solution.solver,
                confidence=solution.confidence,
            )
            break
        row["ms"] = round((time.perf_counter() - started) * 1000)
        rows.append(row)
    return rows


def summarise(rows: list[dict]) -> dict:
    answered = [row for row in rows if row["token"] is not None]
    if not answered:
        return {"total": len(rows), "answered": 0, "exact": 0, "exact_pct": 0.0,
                "exact_ci": 0, "exact_ci_pct": 0.0, "char_pct": 0.0, "mean_ms": 0}
    # Строгое совпадение и совпадение без учёта регистра считаются раздельно:
    # модель отдаёт регистр как получится, и смешивать эти числа нельзя.
    exact = sum(1 for row in answered if row["token"] == row["expected"])
    exact_ci = sum(1 for row in answered if row["token"].upper() == row["expected"].upper())
    total_chars = sum(len(row["expected"]) for row in answered) or 1
    wrong_chars = sum(
        min(len(row["expected"]), distance(row["token"].upper(), row["expected"].upper()))
        for row in answered
    )
    return {
        "total": len(rows),
        "answered": len(answered),
        "exact": exact,
        "exact_pct": round(exact / len(answered) * 100, 1),
        "exact_ci": exact_ci,
        "exact_ci_pct": round(exact_ci / len(answered) * 100, 1),
        "char_pct": round((1 - wrong_chars / total_chars) * 100, 1),
        "mean_ms": round(sum(row["ms"] for row in answered) / len(answered)),
    }


def print_table(rows: list[dict], summary: dict) -> None:
    if not rows:
        print("нет файлов для замера: положи картинки в папку с именем-ответом")
        return
    header = f"{'ФАЙЛ':<28}{'ЖДАЛИ':<10}{'ПОЛУЧИЛИ':<12}{'УВЕР':>6}{'МС':>6}  РЕШАТЕЛЬ"
    print(header)
    print("-" * len(header))
    for row in rows:
        token = row["token"] if row["token"] is not None else (row["error"] or "—")[:10]
        confidence = f"{row['confidence']:.2f}" if row["confidence"] is not None else "—"
        print(
            f"{row['file'][:27]:<28}{row['expected'][:9]:<10}{str(token)[:11]:<12}"
            f"{confidence:>6}{row['ms']:>6}  {row['solver'] or '—'}"
        )
    print()
    print(
        f"итого: строго {summary['exact']} из {summary['answered']} "
        f"({summary['exact_pct']}%), без регистра {summary['exact_ci']} "
        f"({summary['exact_ci_pct']}%), по символам {summary['char_pct']}%, "
        f"среднее {summary['mean_ms']} мс"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Замер точности решателя капчи")
    parser.add_argument("folder", nargs="?", default=str(ROOT / "inbox" / "captcha"))
    parser.add_argument("--config", default=str(ROOT / "config.yaml"))
    parser.add_argument("--solver", action="append", help="только эти решатели, можно повторять")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    folder = pathlib.Path(args.folder)
    if not folder.is_dir():
        print(f"нет папки: {folder}", file=sys.stderr)
        return 2

    config = load_config(args.config)
    chain = build_solver(config.get("captcha"))
    if chain is None:
        print("слой капчи выключен или нечем решать: проверь captcha в config.yaml", file=sys.stderr)
        return 2

    solvers = chain.solvers
    if args.solver:
        solvers = [solver for solver in solvers if solver.name in args.solver]
        if not solvers:
            print(f"нет включённых решателей из списка: {args.solver}", file=sys.stderr)
            return 2

    samples, skipped = load_samples(folder)
    rows = asyncio.run(evaluate(samples, solvers))
    summary = summarise(rows)

    if args.json:
        print(json.dumps(
            {"summary": summary, "rows": rows, "skipped": skipped}, ensure_ascii=False, indent=2
        ))
        return 0

    print_table(rows, summary)
    for item in skipped:
        print(f"пропущено: {item['file']} — {item['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
