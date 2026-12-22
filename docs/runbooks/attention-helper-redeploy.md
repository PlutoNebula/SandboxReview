# Attention-helper SandboxReview 重部署运行手册

本手册记录 2026-12-22 对 [Attention-helper](https://github.com/PlutoNebula/Attention-helper) 执行可复用 SandboxReview Action 重部署的步骤、验收与回滚方式。**这是幂等重部署，不重写 `main` 历史**；如需清空历史从头重建，见文末“清空式重建（破坏性，未执行）”。

> 后续更新：starter workflow 已改为 prepare → review 两个 job。Base 已有 `.sandboxreview` 时 prepare 直接跳过；没有时由 prepare 读取 Base 文档并用 DeepSeek 生成候选配置（详见 [Action 接入文档](../github-action.md#原仓库还没有-sandboxreview-怎么办)）。本手册的 Attention-helper 重部署流程仍以 Base 已有配置为主；Attention-helper 的 prepare 跳过路径见 run 51068519449。

## 部署事实

| 项目 | 值 |
| --- | --- |
| 目标仓库 | `PlutoNebula/Attention-helper`，默认分支 `main` |
| 本次部署时 main | `8e179d7f39ca0f6cdf51f70b6f323be28d6e3745` |
| SandboxReview Action | `PlutoNebula/SandboxReview@1e0fe1b730ec619d95217c2164b71906e0cceccf` |
| Action 文档当前提交 | `3d7c569` |
| Action 模式 | `review-mode: push`（DeepSeek 静态审查 + Base/Head 固定双路动态） |
| 必需 secret | `DEEPSEEK_API_KEY` |
| 目标仓库配置 | `.sandboxreview/project.json`、`.sandboxreview/tests/browser.json` |
| 目标仓库工作流 | `.github/workflows/sandboxreview.yml` |
| 本次重部署运行 | [run 51048478577](https://github.com/PlutoNebula/Attention-helper/actions/runs/51048478577) |

## 一、部署前核对

在 SandboxReview 工作区执行，记录当前提交与目标提交：

```powershell
git -C C:\path\to\SandboxReview fetch origin
git -C C:\path\to\SandboxReview rev-parse origin/main
git -C C:\path\to\Attention-helper fetch origin
git -C C:\path\to\Attention-helper rev-parse origin/main
```

确认以下 Action 提交存在，且工作流引用的 SHA 与它一致：

```powershell
git -C C:\path\to\SandboxReview cat-file -t 1e0fe1b730ec619d95217c2164b71906e0cceccf
Select-String -Path C:\path\to\Attention-helper\.github\workflows\sandboxreview.yml `
  -Pattern 'PlutoNebula/SandboxReview@|project-id:|review-mode:'
```

期望：

- `cat-file -t` 输出 `commit`；
- 工作流引用固定到 `1e0fe1b...`；
- `project-id` 与 `.sandboxreview/project.json` 的 `id` 都是 `attention-helper`；
- 用 actionlint 检查工作流：

```powershell
uvx --from actionlint-py actionlint C:\path\to\Attention-helper\.github\workflows\sandboxreview.yml
```

确认配置可解析且固定套件存在：

```powershell
python -c "import json; from pathlib import Path; p=Path(r'C:\path\to\Attention-helper\.sandboxreview\project.json'); d=json.loads(p.read_text(encoding='utf-8')); assert d['id']=='attention-helper' and (p.parent/d['suite']).is_file(); print('config ok')"
```

确认仓库 secret 名称存在（**不要打印或把值传进命令行参数**）：

```powershell
gh secret list -R PlutoNebula/Attention-helper
```

期望看到 `DEEPSEEK_API_KEY`。若没有：

```powershell
gh secret set DEEPSEEK_API_KEY --repo PlutoNebula/Attention-helper
```

交互输入密钥；或到 **Settings → Secrets and variables → Actions → New repository secret** 新建同名 secret。**不要把密钥写进 workflow 文件或 `workflow_dispatch` 输入**。

## 二、重部署

### A. 幂等重部署（本次实际执行）

不修改仓库、不新增提交，直接用当前 `main` 作为 Base/Head 重新触发，验证部署链路、仓库配置、密钥和运行器仍然可用：

```powershell
$sha = '8e179d7f39ca0f6cdf51f70b6f323be28d6e3745'
gh workflow run sandboxreview.yml -R PlutoNebula/Attention-helper `
  --ref main -f base_sha=$sha -f head_sha=$sha
gh run list -R PlutoNebula/Attention-helper --workflow sandboxreview.yml --limit 1 `
  --json databaseId,event,status,conclusion,url
gh run watch <RUN_ID> -R PlutoNebula/Attention-helper --exit-status
```

`base_sha= head_sha=` 时没有 diff，因此默认 `push` 模式的**静态审查会跳过**，双路动态仍完整执行。这是预期行为，不是失败。

本次结果：run [51048478577](https://github.com/PlutoNebula/Attention-helper/actions/runs/51048478577)，`workflow_dispatch`，2m33s，`success`：

- `stages.static=skipped`，`stages.dynamic=passed`；
- 5 用例 / 46 条断言通过，`coverage.required=5`、`missing=[]`；
- Base 沙箱 `2d1e39d1-3355-4021-b845-11254fbb3d72`、Head 沙箱 `8fad8bd1-9e98-4b93-9470-105626424e72` 均已回收；
- 产物 `sandboxreview-51048478577-1`（约 9.5 MB），含 `review.html`、`static.json`、两侧证据与截图。

### B. 有实际改动时

如果本次重部署还包含配置、workflow 或应用代码提交，正常推送到 `main` 或开同仓库非草稿 PR 即可触发。默认 `push` 模式的验收标准：

- 代码 diff：静态审查应产生结论（`success`；若有审查发现，仍要看 `gate` 的 `allow`/`block` 字段），动态应为 Base/Head 两侧执行同一固定套件；
- 纯文档 diff：静态跳过（无可审查代码），动态仍运行；
- 只有文档或配置、没有代码 diff 时，不把静态跳过误判为覆盖全部改动。

之前的真实代码 diff 验收：Attention-helper [run 51042774503](https://github.com/PlutoNebula/Attention-helper/actions/runs/51042774503)（`d51fc0b` → `ac43b29`，静态 `success` + 动态 `passed`，5/46，2m27s），以及跨仓 demo [run 51044049369](https://github.com/PlutoNebula/sandboxreview-demo/actions/runs/51044049369)（静态 `success`、无覆盖缺口 + 动态通过）。

## 三、运行验收

1. **检查总体结论**：

   ```powershell
   gh run view <RUN_ID> -R PlutoNebula/Attention-helper `
     --json status,conclusion,event,url,headSha
   ```

2. **检查 Artifact**：

   ```powershell
   gh api repos/PlutoNebula/Attention-helper/actions/runs/<RUN_ID>/artifacts `
     --jq '{count:.total_count,artifacts:[.artifacts[]|{name:.name,size_in_bytes:.size_in_bytes}]}'
   ```

3. 下载 Artifact 后核对 `report.json` 的 `status`、`gate`、`stages`、`assertion_counts`、`sides.*.sandbox_destroyed`，并离线打开 `review.html`。
4. 若仓库已有同仓 PR：确认 PR Checks 出现 `SandboxReview`，且关闭旧的内联工作流 PR，避免旧 workflow 被合回 main。本次 PR #2 已验证 `pull_request` 触发（[run 51045232497](https://github.com/PlutoNebula/Attention-helper/actions/runs/51045232497)，2m58s；仅文档改动，静态跳过、动态 5/46）。旧 PR #1 已关闭。
5. 核对没有把密钥打印到运行日志：

   ```powershell
   gh run view <RUN_ID> -R PlutoNebula/Attention-helper --log |
     Select-String -Pattern 'DEEPSEEK_API_KEY'
   ```

   只应看到 `DEEPSEEK_API_KEY: ***` 这类 GitHub 自动脱敏结果；任何明文命中都应立即停止并视为泄漏处理。

## 四、失败处理

| 现象 | 处置 |
| --- | --- |
| `review-mode=push requires the DEEPSEEK_API_KEY repository secret`，在十几秒内失败 | 按上面的 `gh secret set` / Settings 路径配置 secret；无需改 Action/workflow，重跑即可。此前 run 51041314958 已验证该路径不启动沙箱/模型 |
| Base 缺少 `.sandboxreview/project.json` | 两 job 模板的 prepare 会读取 Base 文档并自动生成候选配置后交给 review；已有但不完整的配置直接失败、不覆盖。生成失败时检查文档/密钥/生成日志，也可先手动补配置 |
| 首次浏览器镜像拉取超时 | Action 已在比较前预拉取 `project.json.image` 与 `opensandbox/execd:release-1.3.0`；若仍失败，查看 `docker pull` 日志与镜像可达性 |
| 静态审查 `component_helper_failed` / `required_gap static` | 确认 runner 上的组件解析器读取 stdin 使用 `/dev/stdin`（提交 `1e0fe1b`）；这是本次已修复的 Linux Node 22 问题 |
| 回归门禁阻断 | 这是预期保护；查看 `report.json` 的 `gate.reasons` 与失败断言，修复 Head 后推新提交 |
| 需要暂停/回滚 | `gh workflow disable sandboxreview.yml -R PlutoNebula/Attention-helper`；需要恢复时 `gh workflow enable ...`。撤销工作流变更用 revert 提交；secret 可用 `gh secret delete DEEPSEEK_API_KEY -R ...` 移除后重新配置 |

## 五、密钥轮换与 Action 升级

- 轮换：`gh secret set DEEPSEEK_API_KEY --repo PlutoNebula/Attention-helper`，然后重跑当前/下一次 workflow。
- 升级 Action：改 `.github/workflows/sandboxreview.yml` 里的 `PlutoNebula/SandboxReview@<完整SHA>`；同步更新 [starter workflow](../../templates/github-action/sandboxreview.yml) 与文档；用 `workflow_dispatch` 先跑同 SHA 基线，再看真实 diff 的静态+动态结果。
- 不要依赖可变分支或未固定 tag；权限保持 `contents: read`，不要把模型密钥暴露给 fork PR。

## 清空式重建（破坏性，未执行）

若目标是把 `main` 恢复到原始 `395280f` 再“从零”部署，需要重写或强制更新 `main`（或重建仓库），会改变历史、PR 引用和旧运行链接，**本次未执行**。在明确确认前不要操作；安全替代方案是新建一个干净分支/仓库按 starter workflow 重新接入并验证，保留原 `main` 历史。
