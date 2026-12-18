# 自动化填表格

一个配置驱动的 Windows 表单自动化工具，用于在明确授权和可核验的页面范围内完成题目提取、字段匹配、填写、回读和提交控制。内置腾讯文档、WPS、接龙和问卷星四类平台适配器。

本仓库是可复用的脱敏快照：只包含源码、通用配置模板和自动化测试，不包含真实表单链接、个人信息、登录态、运行日志、提交记录、附件或本机路径。

## 主要能力

- 以 JSON 配置组织平台、账号、字段规则、定时和提交策略。
- 支持文本、单选、多选、文件、签名和定位等题型。
- 支持精确匹配、模糊匹配、默认值、候选随机和缺失项报告。
- 每个任务使用独立浏览器进程和临时目录；同一账号独占运行。
- 可选用 Windows DPAPI 加密保存 Cookie。
- 提交前保留回读和门禁；结果不明确时停止，不静默重复提交。

## 环境

- Windows
- Python 3.12 或更高版本
- Chrome 或 Edge
- 项目依赖以 `pyproject.toml` 和 `uv.lock` 为准

## 安装

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\run.ps1 doctor
```

`run.ps1` 默认优先使用项目 `.venv`；也可以通过 `FORM_AUTOMATION_PYTHON` 指定解释器。

## 配置

[`config/prefill.json`](config/prefill.json) 的个人字段已留空。先运行 `Copy-Item config/prefill.json config/local.json`，在本地副本中填入获授权的测试数据，且不要提交真实姓名、学号、电话、表单链接或账号信息。

[`src/form_automation/test_scope.json`](src/form_automation/test_scope.json) 中的链接均为占位符。旧 `run` 命令只允许执行该范围文件中登记的测试地址；新 `template` 和 `schedule` 命令只对命令行中显式传入的链接生成直接任务。

## 常用命令

登录账号：

```powershell
.\run.ps1 account login --platform tencent --account main
```

逐链接提取题目并生成配置：

```powershell
.\run.ps1 template `
  --url "<已授权的测试链接>" `
  --at "<YYYY-MM-DD HH:mm:ss>" `
  --base-config config/local.json `
  --out config/generated.json
```

执行已生成配置：

```powershell
.\run.ps1 schedule --config config/generated.json
```

先对显式链接做只读检查。确认账号、时间和题目无误，并获得提交授权后，去掉 `--inspect-only` 即可执行填写和提交。

```powershell
.\run.ps1 schedule `
  --url "<已授权的测试链接>" `
  --config config/local.json `
  --at now --inspect-only
```

更多参数可通过下列命令查看：

```powershell
.\run.ps1 --help
.\run.ps1 template --help
.\run.ps1 schedule --help
```

## 定时与回执

调度器收到结果就会唤醒。普通题批量回读，平台自定义控件单独核验。账号相同的任务仍然串行执行。使用北京时间预约时可指定到秒，过期的预约会立即执行。

运行目录下的 summary.json 记录任务开始、主点击和回执时间。未提交或缺少明确成功回执时，浏览器会保留供人工核对。仅在单份任务得到明确的再次提交授权时使用 --allow-repeat-once。即使上次回执不明，此参数也允许再尝试一次。

线上验收需使用真实授权页面、账号和平台回执。公开版不包含私人测试地址或历史授权。详见[架构说明](docs/architecture.md)。

## 安全边界

- 不绕过验证码、扫码、风控、访问控制或小程序限制。
- 不冒用真实签名，不伪造定位，不记录密码、验证码、Cookie 或 token。
- 只对用户明确授权的测试范围执行；不得用未经授权的真实业务表单测试。
- 提交结果不明确时保留现场并等待人工核实，禁止自动重提。
- Cookie 加密文件不可跨 Windows 用户复用。

## 目录结构

```text
src/form_automation/
  adapters/       腾讯、WPS、接龙和问卷星适配器
  cli.py          命令行入口
  configuration.py 配置校验与展开
  runner.py       独立进程调度
  flow.py         单任务执行流程
  safety.py       提交门禁
  sessions.py     账号锁与可选 DPAPI Cookie
  state.py        SQLite 状态和提交记录
config/           通用配置模板
data/             合成测试数据
tests/            单元与流程测试
```
