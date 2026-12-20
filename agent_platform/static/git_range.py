"""Read the pushed tree and its delta without checking out or modifying a user's branch."""
import asyncio
import io
import shutil
import tarfile
from dataclasses import replace
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory

from agent_platform.projects.source import MAX_SOURCE, commit_at, git, source_archive
from agent_platform.static.diff import MAX_DIFF_BYTES, load_diff
from agent_platform.static.review import build_scan


def unpack_head(repository, head, target):
    """Only regular files from the same committed tree as the browser run."""
    target.mkdir()
    size = 0
    with tarfile.open(fileobj=io.BytesIO(source_archive(repository, head)), mode="r:gz") as archive:
        for item in archive:
            name = item.name
            if (PureWindowsPath(name).anchor or "\\" in name or ":" in name
                    or any(part in ("", ".", "..") or part.casefold() == ".git" for part in name.split("/"))):
                raise ValueError("提交中存在不安全的文件路径。")
            if item.isdir():
                continue
            if not item.isfile():
                raise ValueError("提交包含不支持的链接或特殊文件。")
            size += item.size
            if size > MAX_SOURCE:
                raise ValueError("源码归档超过 128 MiB。")
            local = target / name
            if not local.resolve().is_relative_to(target):
                raise ValueError("提交文件超出临时目录。")
            local.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(item) as src, local.open("xb") as dst:
                shutil.copyfileobj(src, dst)


def prepare(workspace, repository, task, scratch):
    # Compare the actual tips, including force pushes and multi-commit deliveries.
    for sha in (task.base_sha, task.head_sha):
        commit_at(repository, sha)
    patch = git(repository, "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
                "--src-prefix=a/", "--dst-prefix=b/", "--unified=3", task.base_sha, task.head_sha, "--")
    if len(patch) > MAX_DIFF_BYTES:
        raise ValueError("推送差异超过 16 MiB，未回退到全量扫描。")
    path = scratch / "changes.diff"
    path.write_bytes(patch)
    if task.diff_file:
        # Never let an unrelated or partial diff hide files changed in this push.
        reference = load_diff(scratch, path)[1]
        provided = load_diff(workspace, task.diff_file)[1]
        if provided != reference:
            raise ValueError("提供的 diff 与两个 SHA 的完整差异不一致，请省略 --diff 让 Git 自动生成。")
    unpack_head(repository, task.head_sha, scratch / "head")


async def scan_range(workspace, profile, task):
    with TemporaryDirectory(prefix="agent-push-") as temp:
        scratch = Path(temp).resolve()
        staging = asyncio.create_task(asyncio.to_thread(prepare, workspace, profile.root, task, scratch))
        try:
            await asyncio.shield(staging)
        except asyncio.CancelledError:
            # The writer thread must release its files before Windows removes the temporary directory.
            await asyncio.gather(staging, return_exceptions=True)
            raise
        scan = await build_scan(scratch, scratch / "head", preview=task.preview, excludes=tuple(task.exclude),
                                options=replace(task.options(), diff_file="changes.diff"))
        scan.update(root=profile.config.repository, target=profile.config.repository,
                    base_sha=task.base_sha, head_sha=task.head_sha)
        scan["diff"].update(path="git diff", source="git", supplied=task.diff_file)
        if task.preview:
            scan["status"] = "preview"
        return scan
