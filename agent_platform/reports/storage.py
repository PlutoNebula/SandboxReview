import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Iterator


@contextmanager
def staged_json(directory: Path, data: dict) -> Iterator[Path]:
    temporary = NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False)
    temporary_path = Path(temporary.name)
    try:
        with temporary:
            json.dump(data, temporary, ensure_ascii=False, indent=2)
            temporary.write("\n")
        yield temporary_path
    finally:
        temporary_path.unlink(missing_ok=True)


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with staged_json(path.parent, data) as staged:
        staged.replace(path)
