# xverif-plugin

面向芯片验证工具链 **[BLANK2077/xverif](https://github.com/BLANK2077/xverif)** 的独立、纯净、跨宿主插件仓库，统一打包全部 5 个顶级 Skills（`xverif`、`xverif-admin`、`x-npi`、`xsimdebug`、`xwiki`）、MCP Server 与最小运行/构建源码集（不包含上游 `tests/`、`fixtures/`、`testinfra/` 与内部开发文档）。

- **运行环境**：Linux / POSIX（Python 3.11+；原生 `xdebug`/`xcov` 编译与查询需要本地 Linux EDA/Verdi 环境与合规 License）。
- **双模式运行**：
  - **共享运行时（Team 推荐）**：设置绝对路径 `XVERIF_HOME`（与可选 `XVERIF_PYTHON`、`XVERIF_TOOLCHAINS_CONFIG`），直接复用团队共享 NFS 部署，成员零编译、零 pip。
  - **自包含模式（个人默认）**：不设 `XVERIF_HOME`，通过 `init` / `build` 在用户缓存目录 `~/.cache/xverif-plugin` 隔离安装依赖与编译原生工具。

---

## 快速安装到各 Agent Harness

> 同一宿主只保留一种注册方式；若此前通过 `make install-all-skill` 或手工 MCP JSON 注册过 `xverif`，请先停用旧配置，避免重复加载。

### 1. Antigravity（`agy` CLI / Antigravity Desktop）

```bash
agy plugin install https://github.com/Lightelligence/xverif-plugin
```

本地检出目录安装或验收：

```bash
agy plugin validate .
agy plugin install "$PWD"
```

也可以直接将干净检出目录放到 `~/.gemini/config/plugins/xverif`。

### 2. OpenCode v2

使用稳定路径克隆本仓库后，**一键安全合并**到 OpenCode 配置（自动备份原有 `opencode.json`，保留已有字段）：

```bash
python3 scripts/xverif_plugin.py install-opencode
```

如需写入指定配置文件或仅预览 JSON：

```bash
python3 scripts/xverif_plugin.py install-opencode --config "${XDG_CONFIG_HOME:-$HOME/.config}/opencode/opencode.json"
# 或仅打印配置，不写入磁盘：
python3 scripts/xverif_plugin.py opencode
```

### 3. Claude Code

在受信任会话中执行：

```text
/plugin marketplace add Lightelligence/xverif-plugin
/plugin install xverif@xverif
```

### 4. Codex

```bash
codex plugin marketplace add Lightelligence/xverif-plugin
codex plugin add xverif@xverif
codex plugin list --marketplace xverif
codex mcp list
```

---

## 运行模式配置

### 模式 A：团队共享运行时（Team 推荐）

由团队 CAD / 工具维护者在共享 NFS 上统一构建 `xverif`（单版本 `make xdebug xcov` 或多版本 `tools/build_toolchains.py`）和共享 Python 环境。成员只需在启动宿主前导出（通常放进团队 `module load` / `setup.sh`）：

```bash
export XVERIF_HOME=/abs/path/to/shared/xverif
export XVERIF_PYTHON=/abs/path/to/shared/conda/bin/python
# 若团队启用了多版本 VCS/Verdi 自动路由：
# export XVERIF_TOOLCHAINS_CONFIG=/abs/path/to/toolchains.json

python3 scripts/xverif_plugin.py doctor
python3 scripts/xverif_plugin.py doctor --native
```

### 模式 B：自包含模式（个人默认）

不设置 `XVERIF_HOME` 与 `XVERIF_PYTHON`，按需初始化私有 Python 环境并编译原生工具：

```bash
# 1. 在 ~/.cache/xverif-plugin/python/<hash> 创建隔离 venv 并安装兼容的 FastMCP 1.x / jsonschema / numpy / Pillow
python3 scripts/xverif_plugin.py init
python3 scripts/xverif_plugin.py doctor

# 2. 在配置好 VERDI_HOME 与匹配 ABI 的 g++ 后，编译原生 xdebug/xcov 到私有缓存
python3 scripts/xverif_plugin.py build -j "$(nproc)"
python3 scripts/xverif_plugin.py doctor --native
```

> 启动 MCP（`serve`）时永不自动联网下载或编译；无 License 冒烟测试可让 Agent 调用 `xverif_bit_convert("8'hA5")` 验证返回 `165`。

---

## 从上游 `BLANK2077/xverif` 零冲突同步

本仓库通过 `scripts/sync_upstream.py` 从上游 `BLANK2077/xverif` 拉取纯净运行时代码与 Skills，与上游无 Git 合并冲突：

```bash
# 探测上游是否有更新的 xverif-X.Y.Z release tag
python3 scripts/sync_upstream.py --check-release

# 自动同步上游最新正式 release tag（xverif-X.Y.Z）
python3 scripts/sync_upstream.py --latest-release

# 或显式指定分支/tag（如 master 或 xverif-1.1.0）
python3 scripts/sync_upstream.py --ref master

# 或从本地上游检出目录离线同步
python3 scripts/sync_upstream.py --source /path/to/xverif
```

同步脚本会自动：
1. 清理旧的同步目录，避免上游已删除文件残留；
2. 同步全部 5 个 Skills（自动排除 `skills/tests/`）、`INPUTS` 运行/构建最小集（自动排除 `mk/local.mk`）与 `LICENSE`；
3. 将 `plugin.json` / `.claude-plugin/plugin.json` 的 `version` 对齐到上游 `pyproject.toml`，并写入 `.upstream-sync.json` 记录上游 commit 与版本；
4. 校验所有必填运行时文件以及 `xdebug/specs/actions/actions.yaml` 中全部 action 示例均完整存在。

GitHub Actions 中的 **Sync upstream xverif** 每天凌晨 `03:00`（北京时间 / `19:00 UTC`）自动通过 `git ls-remote` 探测上游是否有新的 `xverif-X.Y.Z` 正式发布 tag：无新版本时秒级跳过，有新版本时自动同步、跑完单测并创建/更新滚动 PR；亦支持手动触发并指定任意 `ref`。
