# ZIP 浏览与解压工作台

一个把素材 ZIP **先看清楚、再安全放进已有工程目录** 的全栈工作台。
技术栈：React 18 + Vite（前端）、Python 3.12 + FastAPI（后端）、SQLite（WAL 持久化）、
应用独占管理的本地目录（归档库 / 隔离目标 / 作业暂存与备份）。

所有文件操作只发生在应用工作区（默认 `/data/workspace`，本地开发为 `backend/.dev-data/workspace`），
应用假定没有外部进程并发修改受管目录；应用内部用目标级 `flock` 独占锁保证同一目标
同一时刻只允许一个提交。

---

## 1. 一键启动（Docker Compose）

```bash
docker compose up --build
# 浏览器打开 http://localhost:8000
```

- 前端构建产物由后端在同一端口静态托管，应用根路径即工作台页面。
- 持久化数据位于命名卷 `workbench-data`（容器内 `/data/workspace`）。
- 健康检查：`GET /api/health`。
- FastAPI 自带的 OpenAPI/Swagger 在 `http://localhost:8000/docs`（本项目为全栈应用，
  按任务约定不强制要求 Swagger UI，但该地址可直接使用）。

### 测试账号

| 用户名 | 密码 |
| --- | --- |
| `demo` | `demo1234` |

可用环境变量 `APP_DEMO_USER` / `APP_DEMO_PASSWORD` 覆盖。

---

## 2. 本地开发启动（不用 Docker）

需要 Python 3.12 与 Node 22。

### 后端

```bash
cd backend
/opt/python-3.12/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
APP_WORKSPACE=$(pwd)/.dev-data/workspace \
APP_STATIC_DIR=../frontend/dist \
.venv/bin/uvicorn app.main:app --reload --port 8000
```

### 前端（热更新开发服务器，自动代理 /api 到 8000）

```bash
cd frontend
/opt/node-22/bin/npm install --cache .npm-cache --registry=https://registry.npmmirror.com
/opt/node-22/bin/npm run dev --cache .npm-cache
# 打开 http://localhost:5173
```

生产构建：`npm run build`，产物在 `frontend/dist`，后端会从 `APP_STATIC_DIR` 托管它。

---

## 3. 验证方式

### 3.1 后端单元/集成测试（55 个）

```bash
cd backend
.venv/bin/pytest
```

覆盖：严格中央目录解析与坏格式拒绝、路径安全规则、NFC+casefold 碰撞、文件-后代冲突、
递归选择、限额（条目数/单项/总量，按实际输出计数）、CRC 篡改、故障注入回滚、
进程重启恢复、恢复失败转待人工恢复、目标独占锁、重复提交、符号链接拒绝、提交中取消、
FastAPI 鉴权与完整接口生命周期。

### 3.2 端到端验证脚本（53 项检查，真实 HTTP + 真实进程重启）

```bash
# 先构建前端，再执行（脚本会自行拉起/杀掉 uvicorn）
cd frontend && /opt/node-22/bin/npm run build --cache .npm-cache && cd ..
backend/.venv/bin/python e2e/run_e2e.py
```

脚本实际验证了本任务的关键链路：

1. 登录鉴权、静态页面托管；
2. 样本 ZIP 严格解析（重名条目按序号区分、stored/deflate 并存）；
3. 加密 / ZIP64 / bzip2 / 分卷归档被**明确拒绝**（HTTP 422，含原因）；
4. 隔离目标样本（未改大文件 `big/unchanged.bin` + 两个待覆盖小文件 `cfg/a.ini`、`cfg/b.ini`）；
5. 整份映射校验 → 暂存（CRC + 实际输出量 + 限额）；
6. 在第 7 次落位（首次覆盖 `cfg/a.ini`）注入失败，并模拟**恢复过程本身失败**：
   作业进入 `needs_manual_recovery`，备份保留、字节数有记录，不假报已回滚；
7. **SIGTERM 杀掉服务再启动**：SQLite + 写前日志让作业保持待恢复状态，备份仍完好；
8. 解除注入后重试恢复：`a.ini` 原内容字节级还原、`b.ini` 与大文件从未被改动、
   新建目录被撤销；
9. 重新暂存并正式提交，按清单对**实际目标**逐项核验（存在性、非符号链接、大小、CRC32）；
10. 重复提交返回 409，不产生第二份覆盖；取消请求只登记，终态在处理/恢复结束后给出。

> 本 README 只声明上述实际执行过的验证。当前沙箱未安装 Docker 守护进程，
> 因此 `docker compose build` 未在本环境实跑，Dockerfile/Compose 已按多阶段构建配置交付。

### 3.3 手工演练路径（界面）

1. 用 `demo / demo1234` 登录；
2. 点「生成常规样本」与「生成隔离目标样本」；
3. 在归档表勾选条目（勾选目录会递归纳入），表中 `dup.txt` 出现两次、以 `#3`/`#4` 区分；
4. 给第二个 `dup.txt` 选择「改名」填入 `renamed/dup-4.txt`，设置限额后「创建作业并规划」；
5. 观察映射冲突提示与目标树，依次执行「暂存」→ 布置故障注入（第 7 次替换后中断，
   可勾选模拟恢复失败）→「正式提交」；
6. 观察回滚/待恢复状态、事件流与备份字节；解除后重试恢复，再重新暂存提交；
7. 提交成功后点「按清单核验实际目标」查看逐项 ✅。

---

## 4. 功能与安全设计要点

### 4.1 严格 ZIP 支持面（`app/zipreader.py`）

手工解析 EOCD 与完整中央目录，并交叉校验每个本地文件头：

- **支持**：单卷、未加密、非 ZIP64、压缩方式仅 stored(0)/deflate(8) 的常规文件与目录；
- **明确拒绝**：加密条目、ZIP64（定位器/占位字段/扩展头）、分卷多磁盘、
  其他压缩方式（如 bzip2）、符号链接与特殊 inode 节点、截断/尾随异常/非 ZIP 文件；
- 条目唯一身份是中央目录**序号 seq**，文件名允许重复，绝不以文件名作唯一键；
- 展示原始名称、压缩方式、声明压缩/展开大小、CRC32、标志位、Unix 模式位。

### 4.2 可移植路径口径（`app/paths.py`）

- 碰撞身份：`unicodedata.normalize("NFC", 路径).casefold()`，不依赖底层文件系统大小写敏感性；
- 拒绝：绝对路径与驱动器号、反斜杠、空/`.`/`..` 分量、控制字符（含 NUL/DEL）、
  Windows 保留设备名（`NUL`、`COM1`、`LPT9`，含 `NUL.txt` 形式）、分量首尾空格、
  分量末尾点；
- 所有目标路径拼接后再次 `resolve()` 确认未逃逸受管根目录；
- 文件与其后代路径同时存在（如 `dir` 是文件又要写 `dir/child`）按冲突拒绝；
- 目标树扫描与提交前检查均使用 `lstat` 语义，**符号链接/重解析点只记录不跟随**，
  归档中的链接/特殊节点在解析阶段即被拒绝。

### 4.3 先整份校验、再逐条暂存（`app/planner.py` / `app/staging.py`）

- 规划阶段为每个文件确定 `skip / overwrite / rename` 与最终相对路径，整份映射
  存在任何错误即 `valid=false`，不能进入暂存；
- 暂存目录为作业独占：流式解压（64 KiB 分块），**按实际输出字节**强制三项限额
  （条目数、单项展开、总展开），声明大小只做初筛、不被信任（防压缩炸弹/篡改声明）；
- 每个条目落盘后核对实际大小与 CRC32，失败立即中止并报错，任务进入 `failed`，
  不会显示“已完成”。

### 4.4 提交策略：写前恢复日志（`app/journal.py`）

题目给出两种方案，本实现选择**写前恢复日志（journal）**：

- 相比影子树：不必复制未改动的大文件；代价是需要为每个覆盖/新建文件与新目录
  记录意图、备份与恢复次序；
- 每条变更先 `fsync` 追加 `intended` 日志，再动文件系统，完成后追加 `done`；
- 覆盖：先把原文件流式复制到作业 `backup/` 并 fsync，再用临时文件 + `os.replace`
  原子落位；新建：同样临时文件 + 原子替换；新目录：先记意图再 `mkdir`；
- 恢复按日志**反向次序**执行：覆盖项用备份原子还原、新建项删除、新目录仅在空时移除；
- 恢复本身任何一步失败：保留全部备份，作业标记 `needs_manual_recovery`，
  **绝不假报已回滚**；界面与 API 均显示待恢复原因与保留字节，可在排除原因后
  调用 `/api/jobs/{id}/recover` 重试；
- 成功提交并核验通过后才清理备份。

### 4.5 独占、取消与终态语义

- 目标级 `flock` 独占锁：两个作业争同一目标时只有一个能进入提交，另一个立即失败且
  不会触碰目标；已提交作业再次提交返回 409（重复点击不产生第二份覆盖）；
- 取消只是**登记请求**（持久化到 SQLite）：暂存/应用循环观察到请求后停止，
  已应用的部分走完日志恢复，**恢复结束后才给出 `cancelled` 终态**；
- 作业状态机：
  `draft → planning → staging → staged → applying → verifying → committed`，
  异常分支为 `failed / rolled_back / cancelled / needs_manual_recovery`；
- 进程重开：启动时扫描 SQLite，配合写前日志恢复未完成提交；`staging` 中断标记为
  失败可重新发起；待人工恢复状态在重启后原样保持。

### 4.6 界面联动

条目表（序号/原始名/压缩方式/声明大小/CRC/标志位）、递归选择、映射动作与冲突列表、
三项限额、目标树（标注 symlink）、暂存与提交的逐步进度条、备份复制字节、
持久事件流、故障注入面板、恢复与按清单核验结果，全部通过作业轮询实时联动。

---

## 5. 目录结构

```
.
├── backend/
│   ├── app/
│   │   ├── main.py        # FastAPI 路由、鉴权中间件、静态托管
│   │   ├── manager.py     # 作业生命周期编排、后台线程、启动恢复
│   │   ├── zipreader.py   # 严格中央目录/本地头解析与 CRC 校验
│   │   ├── paths.py       # 路径安全与 NFC+casefold 碰撞口径
│   │   ├── planner.py     # 递归选择与整份映射规划
│   │   ├── staging.py     # 流式暂存、实际输出限额、CRC
│   │   ├── journal.py     # 写前恢复日志、回滚、目标核验
│   │   ├── target.py      # lstat 目标树与 flock 独占锁
│   │   ├── db.py          # SQLite(WAL) 持久层
│   │   └── samples.py     # 可生成的 ZIP / 隔离目标 / 坏格式样本
│   ├── tests/             # pytest 55 个
│   └── requirements.txt
├── frontend/
│   ├── src/               # React 工作台（api.js / App.jsx / styles.css）
│   ├── package.json
│   └── vite.config.js
├── e2e/run_e2e.py         # 真实 HTTP + 进程重启的端到端脚本（53 项检查）
├── Dockerfile             # 前端构建 + 后端运行多阶段镜像
└── docker-compose.yml
```

## 6. 主要 API 摘要

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/auth/login` | 演示账号登录，返回 Bearer Token |
| POST | `/api/samples/archive?kind=` | 生成 standard/collision/unsafe 样本 ZIP |
| POST | `/api/samples/bad-archive?kind=` | 生成 encrypted/zip64/bzip2/multivolume/crc-tampered 坏样本 |
| POST | `/api/samples/target` | 生成隔离目标（大文件+两个待覆盖小文件） |
| POST | `/api/archives/upload` | 上传 ZIP，注册时即做严格解析（不合格 422） |
| GET | `/api/archives/{id}` | 中央目录条目视图（seq/名称/方式/大小/CRC） |
| GET | `/api/targets/{id}/tree` | lstat 目标树（不跟随符号链接） |
| POST | `/api/jobs/{id}/plan` | 提交选择、动作、限额，返回整份映射校验结果 |
| POST | `/api/jobs/{id}/stage` | 后台暂存（CRC/实际输出量/限额） |
| POST | `/api/jobs/{id}/fail-inject` | 布置故障注入（第 N 次替换后中断/模拟恢复失败） |
| POST | `/api/jobs/{id}/commit` | 取独占锁并按写前日志正式提交 |
| POST | `/api/jobs/{id}/cancel` | 只登记取消请求 |
| POST | `/api/jobs/{id}/recover` | 待人工恢复后的重试恢复 |
| GET | `/api/jobs/{id}/verify` | 按清单核验实际目标（存在/类型/大小/CRC） |
