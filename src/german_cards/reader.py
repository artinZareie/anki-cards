from pathlib import Path


def read_word_list(path: str | Path) -> list[str]:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return list(dict.fromkeys(
        line.strip()
        for line in lines
        if line.strip() and not line.strip().startswith("#")
    ))
