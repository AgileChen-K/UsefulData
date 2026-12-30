# GenShield 数据管理平台

数据清洗和二次打标平台。程序在 `label-platform/`，首次启动会从 `prompt/` 读取默认维度提示词。

## 启动

1. 安装 PostgreSQL 16，并准备 Python 3.13。
2. 安装依赖：

```bash
pip install -r label-platform/requirements.txt
```

3. 复制示例配置，填入本机数据库密码和访问密码：

```bash
copy label-platform\data.example\db.json label-platform\data\db.json
copy label-platform\data.example\access.json label-platform\data\access.json
```

4. 启动：

```bash
cd label-platform
python server.py
```

浏览器打开 http://127.0.0.1:8765

`data/db.json`、`data/access.json`、上传文件和数据库备份只留在本机，不要提交到仓库。

## Docker Compose 开发环境

首次在空数据目录中运行 `python3 init-dev.py`，然后运行 `docker compose up -d --build`。
默认以 UID/GID 1000 运行应用。其他 Linux 用户可在启动命令前加上 `DEV_UID=$(id -u) DEV_GID=$(id -g)`。

打开 http://localhost:8765/ ，用户名可填 dev，密码见 `label-platform/data/access.json`。
端口 8765 发布到所有网卡，HTTP 仅适合可信网络。数据库只在 Compose 网络内提供服务。

- 修改 Python 文件后执行 `docker compose restart web worker`，仅修改访问密码时重启 web 即可。
- 修改依赖后执行 `docker compose up -d --build`。
- 用 `docker compose logs -f web worker` 查看日志，用 `docker compose down` 停止。保留 pgdata 卷和本地 data 目录以便下次启动。

开发环境由 web、worker 和 db 组成。独立 worker 消费数据导入、扫描、审核和发布队列。直接运行 python server.py 时自动启用进程内消费者。详见 [任务、版本、备份恢复和回归测试](label-platform/README.md)。

## v1.1 验证版

- 导入、清洗扫描、审核和发布由后台任务执行。任务中心展示进度和模型用量，支持失败重试。
- 支持数据集版本记录与对比、质量检查、数据库迁移和备份恢复验证。
- 样本库采用游标翻页和分批检索，任务用量异步汇总，清洗列表合并并发刷新。Web 启动时预建 24 条数据库连接，多副本部署前请核对连接预算。

已有环境升级前，请先备份 PostgreSQL 和本地数据目录，确认没有运行中的任务。保留现有配置和数据卷，使用 `docker compose up -d --build` 更新服务。首次初始化脚本仅用于空环境。

本轮通过 48 项自动化测试。百万级样本下，32 个 HTTP 客户端持续并发 10 分钟，42,475 次请求无错误，P99 为 51.6 毫秒。单个 Firefox 探针完成 480 次切页，P99 为 149 毫秒。测试使用本机网络和模拟模型响应。详见[压测方法、各轮结果与适用范围](docs/v1.1/latency.md)。
