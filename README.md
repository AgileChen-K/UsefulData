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
