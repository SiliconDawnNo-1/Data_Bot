<!-- 一个 Issue 一个 PR。正文必须包含 Why / What / Verification / Risk。 -->

## Why

Closes #

<!-- 这个 PR 解决什么问题。引用 Issue 的验收标准。 -->

## What

<!-- 改了什么，按文件或模块列出。说明关键设计选择。 -->

## Verification

必须贴命令与结果，不接受"测试已通过"这类自述。

- [ ] `bash scripts/gate.sh` 通过

末尾输出：

```text
gate: PASS
```

- 新增或修改的测试：
- 手工或行为验证（UI 贴截图，数据贴 trace_id 或 SQL）：

## Risk

- 对齐：是否只做 Issue 范围内的改动，有没有未声明的假设？
- 影响面（low / medium / high）：是否触碰 `contracts/`、`schemas/`、`config/`、DDL、RLS、缓存键、隐私规则？
- 回滚方式：一条 revert，旗帜开关，还是需要手工修数据？
- 失败如何被发现：测试、日志、监控还是用户投诉？
- 验收标准逐条对应：

## Checklist

- [ ] 一个 Issue 一个 PR，没有夹带无关修复
- [ ] 未提交密钥、token、个人路径
- [ ] 契约与阈值未复制到第二处；必要变更已同步 SSOT
- [ ] 行为变化已更新文档
- [ ] 已声明风险标签（`risk:low` / `risk:medium` / `risk:high`）
