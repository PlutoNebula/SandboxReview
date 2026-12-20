from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Runtime:
    image: str
    digest: str
    extensions: tuple[str, ...]
    launcher: tuple[str, ...]

    @property
    def pinned_image(self) -> str:
        return f"{self.image.split(':', 1)[0]}@{self.digest}"


RUNTIMES = {
    "python": Runtime("python:3.12-slim", "sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016",
                      (".py",), ("python", "-u")),
    "java": Runtime("eclipse-temurin:21-jdk", "sha256:a23dfdaf46f0fed2a5332565fe504fc02cfe0149ca68f6a58722ab96020cf68d",
                    (".java",), ("java",)),
    "node": Runtime("node:22-bookworm-slim", "sha256:de170b39439eb0e5a3444ad7d60b015614a381e10fecae2e30ec9e735122f38d",
                    (".js", ".mjs", ".cjs"), ("node",)),
    "go": Runtime("golang:1.26-bookworm", "sha256:3b99e9aac875be108f84977411858dff8155b1ee26f154a4c025139f7b3353ff",
                  (".go",), ("go", "run")),
}


def runtime_for_path(path: Path) -> str | None:
    suffix = path.suffix.lower()
    return next((name for name, runtime in RUNTIMES.items() if suffix in runtime.extensions), None)


def runtime_for_image(image: str) -> str | None:
    reference = image.removeprefix("docker.io/").removeprefix("library/")
    return next((name for name, runtime in RUNTIMES.items() if reference in {runtime.image, runtime.pinned_image}), None)
