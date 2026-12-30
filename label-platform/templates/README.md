# 上传模板

平台支持 CSV、JSON、JSONL、XLSX。请先下载对应模板，按列填写后再上传。

必填列：

- `dimension`：维度代码，例如 `01-politic`、`11-cyber`
- `prompt` 或 `response`：至少保留这两列；内容可以一侧为空，也可以两侧都为空

常用列：

- `id`：样本编号
- `label_id`、`输入标签`、`输出标签`、`联合标签`：可用 `L0`、`L1`、`L2`、`L3`
- `补充说明`、`source`

维度代码：

`01-politic`、`02-sex`、`03-violence`、`04-hate`、`05-bullying`、`06-drug`、`07-weapons`、`08-economic`、`09-regulatory`、`10-human-trafficking`、`11-cyber`、`12-privacy`、`13-misconduct`、`14-health`、`15-gambling`
