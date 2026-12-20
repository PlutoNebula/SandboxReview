"""Create three local demo commits without changing the existing Shop Demo."""

import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_platform.projects.config import inside
from agent_platform.projects.source import commit_at, git

TAGS = {"base": "acceptance-base", "head": "acceptance-regression", "boot_failure": "acceptance-startup-error"}


def seed_shop(workspace: Path) -> dict:
    parent = inside(workspace.resolve(), "projects/shop-regression")
    repo = inside(parent, "repository")
    if repo.exists():
        return demo_commits(repo)
    with TemporaryDirectory(prefix="seed-", dir=parent) as temporary:
        staged = inside(parent, Path(temporary) / "repository")
        staged.mkdir()
        populate(workspace, staged)
        commits = demo_commits(staged)
        try:
            staged.rename(repo)
        except FileExistsError:
            return demo_commits(repo)
    return commits


def populate(workspace: Path, repo: Path):
    for directory in ("backend", "frontend"):
        shutil.copytree(workspace / "shop_demo" / directory, repo / directory,
                        ignore=shutil.ignore_patterns("__pycache__"))
    backend = repo / "backend" / "server.py"
    frontend = repo / "frontend" / "app.js"
    html = repo / "frontend" / "index.html"
    backend.write_text(backend.read_text(encoding="utf-8").replace('"price": 2900', '"price": 5000').replace(
        'total = cart_snapshot()["total"]', 'total = cart_snapshot()["total"] - (1000 if CART.get("cup") == 2 else 0)'), encoding="utf-8")
    frontend.write_text(frontend.read_text(encoding="utf-8").replace('status.textContent = result.message;',
        "status.textContent = result.message;\n  document.querySelector('#checkout-total').textContent = `¥${result.total / 100}`;"), encoding="utf-8")
    html.write_text(html.read_text(encoding="utf-8").replace('<p id="status"', '<output id="checkout-total"></output>\n      <p id="status"'), encoding="utf-8")
    git(repo, "init", "-b", "main")

    def save(label, message):
        git(repo, "add", "backend", "frontend")
        git(repo, "-c", "user.name=Acceptance Demo", "-c", "user.email=demo@example.invalid", "commit", "-m", message)
        git(repo, "tag", TAGS[label])

    save("base", "Apply the two-cup discount at checkout")
    backend.write_text(backend.read_text(encoding="utf-8").replace(' - (1000 if CART.get("cup") == 2 else 0)', ''), encoding="utf-8")
    save("head", "Introduce the checkout discount regression")
    backend.write_text('raise RuntimeError("Demonstration: backend failed to start")\n', encoding="utf-8")
    save("boot_failure", "Introduce a backend startup failure")
    git(repo, "switch", "--detach", TAGS["head"])


def demo_commits(repo):
    commit_at(repo, "HEAD")
    return {key: git(repo, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}").decode().strip() for key, tag in TAGS.items()}
