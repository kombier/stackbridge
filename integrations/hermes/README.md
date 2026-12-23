# StackBridge 与 Hermes

完整使用和部署方式见 [本地语音助手](../../docs/voice-assistant.md)。

- `session_client.py`：同用户认证的原生网关客户端，只访问指定 Telegram 私聊路由。
- `native_worker.py`：在 Hermes 原有环境运行的 JSONL sidecar，持续复用连接并清理事件订阅。
- `setup_local.py`：准备私有运行配置，可安装本项目的 macOS 登录服务。
- `verify_runtime.py --run`：固定录音、真实机器人和独立验收会话的完整联调；结束时恢复原会话。
- `speech.example.json`：语音选择基线；实际配置和模型路径在忽略的 `runtime/` 下。

## 原生接口扩展

上游基线 `bf0203a794a07aac3ff764972ab9087baa4e4f4e` 的 `session.resume` 只打开历史，不改变 Telegram 路由，插件消息注入也禁止会话控制。本次增加 `session.route.change`，复用原生 `/new`、`/resume` 处理逻辑；`session.route.echo` 复用该路由现有的发送适配器，补齐语音转写在 Telegram 的显示。

Hermes 源码在 `/Users/kombier/.hermes/hermes-agent`，工作分支为 `feature/messaging-route-controls`。个人 fork：<https://github.com/kombier/hermes-agent>，`upstream` 为 NousResearch。修改尚未提交或推送；升级前先保留并整理这项定制，不能按旧的“零源码补丁”记录处理当前工作区。

```json
{
  "session_id": "<当前逻辑会话ID>",
  "expected_session_id": "<当前物理会话ID>",
  "operation": "new",
  "title": "新名字"
}
```

切换时用 `operation: "switch"` 和 `target_session_id`，不传 `title`。目标限同路由，目前支持没有话题的私聊。执行中、排队或存在丢失任务时返回 `session_busy`；过期路由返回 `stale_route`；重复名称在创建前返回 `title_conflict`。请求超时后先查询实际路由，不自动重发新建。

手机命令与语音接口按路由串行。移动路由后，旧会话挂载成为只读，后续消息进入新选择。取消仍用执行代数约束的 `session.interrupt`，不通过新建隐式取消任务。

回归入口：Hermes 的 `scripts/run_tests.sh tests/gateway/test_messaging_route_controls.py`。会话操作全部使用原生接口，不直接修改客户端数据库。恢复材料及本机验收结果位于项目忽略的 `backups/`。此前误发到其他 Telegram 聊天的命令不在本项目的恢复范围内。

## 语音转写回显

`session.route.echo` 接受当前 `session_id`、`expected_session_id`、`request_id` 和待显示的 `text`，只向已授权的同一私聊发送，不接收聊天目标或凭证，不再次执行模型，也不直接追加历史行。会话切换后拒绝旧目标。当前 owner 进程保留最近 128 个回执；不明确的发送不自动重试，进程重启后也不重放，以免重复。

StackBridge 的 sidecar 将识别原文加上“🎙 StackChan”来源标识后调用该接口。事件 `telegram.transcript` 保存发送状态和 message ID，失败则记录 `telegram.transcript_failed`；不重新提交 Hermes 任务。正式回复由 Hermes 原有 Telegram 通道发送。后台会话一致、转写可见、正式回复投递分别验证。

## 完整共享上下文

普通提问使用 `prompt.submit(text=识别原话, api_text=本轮语音提示与原话)`，因此历史的用户消息保留原话。回显只负责 Telegram 的气泡显示，不参与消息角色判定。

已在 StackBridge 执行的本地控制使用 `session.route.record`，参数在 echo 的基础上增加实际确认文字 `response`。要求 `session:control`，只允许当前已授权的无话题私聊；同一 `request_id` 和相同内容返回同一持久 admission，不重复写入或调用模型。其私有 `completed_turn_v1` 入队后等待原生 FIFO 排序，在终态事务中一起追加 user 指令和 assistant 确认，随后通过原通道发送确认。普通 `prompt.submit` 不能传入这个私有信封。追加完成后更新同一模型实例的消息计数，下一次推理读取更长的原生历史，保持系统提示及既有缓存前缀。

新建/切换成功的回合归入目标会话；普通控制固定使用收到指令时的会话，不在路由变化后改投。尚在执行的任务不被模式/音量等控制打断，其历史完成后再记录控制回合。

回归：`scripts/run_tests.sh tests/gateway/test_completed_messaging_turn.py tests/gateway/test_messaging_route_controls.py tests/gateway/test_canonical_wire_contract.py tests/tui_gateway/contracts/test_generated.py`。端到端用临时 Hermes home、真实原生认证通道、Telegram 适配器入口和真实模型调用管线，仅提供商 HTTP 服务及 Telegram 发包使用隔离替身，直接断言发给提供商的上下文、角色、幂等、忙碌队列和模型实例复用；不等同于手机 Telegram 界面验收。
