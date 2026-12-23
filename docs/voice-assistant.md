# 本地语音助手

StackBridge 将 StackChan 作为 Hermes 的语音和硬件入口。录音、表情和扬声器在机器人上，识别、合成和交互控制在 Mac 上，事项执行使用现有 Hermes。Telegram 与机器人共用指定私聊的当前会话。

```mermaid
flowchart LR
    A[轻点 StackChan 正面屏幕录音] --> B[Opus 解码与 Silero VAD]
    B --> C[本地 Qwen3 ASR 1.7B]
    C --> D[语音控制器]
    D --> E[Hermes 原生会话接口]
    T[Telegram] <--> E
    E --> F[本地 Qwen3 TTS 1.7B Serena]
    F --> G[流式 PCM 转 Opus]
    G --> H[StackChan 扬声器与嘴型]
    E --> I[现有 terminal 工具调用机器人 CLI]
    I --> J[社区 MCP 硬件工具]
    J --> A
```

## 使用

轻点正面屏幕，提示音结束后说指令。停顿约 0.7 秒结束一句话；没有有效人声时约 8 秒结束，最长录音 25 秒。每次回复后回到待机，下一轮再次轻点屏幕。录音中再次轻点可提前结束本句；播报中轻点会停止声音并开启一次新录音。

当前按用户确认的范围将机器人作为触摸屏语音终端：**语音唤醒和头部动作已停用**。本机构建设置为 `CONFIG_WAKE_WORD_DISABLED=y`、`CONFIG_STACKCHAN_HEAD_MOTION_ENABLED=n`。固件保留舵机电源关闭，不启动动作任务，也不执行开机回零；已有唤醒模型即使仍在资源分区，也不会初始化或运行。

| 说法 | 行为 |
|---|---|
| 新开一个对话 | 在同一 Telegram 路由新建会话 |
| 新开一个对话，名字叫服务器维护 | 新建并命名；重名时提示换名 |
| 有哪些会话 | 播报同路由最近的已命名会话，最多八个 |
| 切换到服务器维护那个会话 | 使用唯一名字或名称片段 |
| 切换到第二个会话 | 使用刚才播报的列表序号 |
| 取消当前任务 | 停止当前执行代数的任务，核对停止后播报 |
| 别说了 / 停止播报 | 停止当前声音 |
| 再说一遍 / 重新播报 | 重播本会话上次语音任务的结果 |
| 切换到简洁模式 / 详细模式 | 调整后续语音请求的提示词 |
| 音色改为 Serena / 薇薇安 / 福叔 | 切换已配置的本地预设声音 |
| 音量调到30 | 调整机器人音量 |
| 其他话语 | 交给当前 Hermes 会话处理 |

播报中轻点屏幕，提示音后说新指令。轻点只改变录音和播报，不隐式取消 Hermes 的执行任务；要停止执行，请说“取消当前任务”。尚未实现任意时刻直接开口的全双工打断或可靠回声消除。

## 会话与任务

机器人识别到的内容会通过原生 `session.route.echo` 在指定 Telegram 私聊中回显为“🎙 StackChan”消息。Bot 不能冒充用户发送气泡，因此这是带来源标识的机器人消息；显示回显不创建另一个任务，也不重复写入 Hermes 上下文。`telegram_transcript_echo` 默认开启，成功记录 Telegram message ID；投递失败记录在调试日志，不自动重发执行指令。Hermes 的正式回复仍由原有 Telegram 通道投递。

共享的是 Hermes 的完整原生对话历史，而不只是当前会话 ID。普通语音提问以原话写入 `user`，模型回答写入 `assistant`；语音模式和机器人工具说明通过 `api_text` 只用于当轮推理，不混入保存的原话。Telegram 的“🎙 StackChan”气泡来自 bot，但其来源气泡身份不决定 Hermes 历史中的消息角色。

模式、音色、音量、会话列表、取消、重播和停止播报等本地控制，通过原生 `session.route.record` 将原始指令和实际确认结果作为一组 `user` / `assistant` 回合放入同一条持久消息队列，不再调用模型执行或确认。失败的本地意图也记录拒绝原因。队列忙时排在当前任务后面，原子提交历史和终态回执后，通过原有 Telegram 通道发送确认；停止播报的确认只显示在 Telegram，不出声。新建/切换会话的指令及确认归入操作成功后的目标会话，其他控制固定归入接收时的会话；路由变化会明确拒绝，不能把旧操作写到另一会话。

回合按 `request_id` 幂等，相同请求不会重复插入或再次推理。历史仅追加，保留已有模型实例、系统提示和缓存前缀。下一轮无论从 Telegram 还是机器人进入，都会读取这些用户指令及回复；临时“好，我来处理”和周期进度提示是播放状态，不冒充模型回答。投递或写入失败保留原始输入、结果和回执日志，不自动重做已执行的操作。

每次指令执行前重新读取权威路由。手机新建或切换后，控制器每两秒核对并跟随；不向已离开的会话继续发消息。录音期间发生切换时提示再说一次，避免把半句话交给另一个上下文。

语音新建、切换要求相关会话没有执行、排队或丢失待确认的任务。普通新问题遇到繁忙会话时提示等待或取消，不暗中打断或重复执行。只有语音入口提交的任务自动播报结果；手机切换后停止旧会话的播报，但不取消旧任务。

服务重启后根据已保存的 admission 回执继续查询原任务，禁止自动重新提交。未知执行状态请在 Telegram 确认。简洁/详细模式是语音入口的逐轮提示，不改 Hermes 的 SOUL、全局人格或已有系统提示缓存。可在私有配置的 `modes` 中编辑提示词。

任务需要审批或交互追问时，机器人提醒到 Telegram 确认；这一版不通过语音代答审批。

音色、模式和可重播结果保存在本地状态，当前会话不匹配时不会重播旧会话内容。回复中的代码和链接留在会话；默认最多播报 600 字，较长内容提示查看完整会话。机器人用头像、眨眼和音频嘴型表现倾听、思考、说话和待机，不自动驱动舵机。执行中的长任务默认每 30 秒提示“还在处理中，完成后告诉你”；`progress_interval_seconds` 可设为 15..600，或 0 关闭。重连成功后控制器会恢复状态，避免设备已连接却仍显示离线。

本机使用社区 M5Stack Avatar 的经典眼睛和嘴型，保留 MIT 署名。可运行 `firmware/scripts/avatar_convert/render_community_face.py` 生成 14 个表情/嘴型，再用同目录 `convert_avatars.py --src runtime/avatars/community` 转为本地固件资源；编译前须检查转换输出，避免使用仓库原有的 1×1 黑色占位图。

头部动作和自定义唤醒的代码、校准及研究备份保留供后续恢复，当前不纳入使用或验收。连续转头故障尚未解决；自定义 MultiNet 唤醒曾通过连续正例，但也出现漏检和误触发，不能当作已经稳定交付的能力。相关候选镜像和记录在忽略的 `backups/2026-11-01-product-readiness/`。后续重新启用时须单独验证。

`runtime/assistant.json` 的 `tts_instruct` 可设置合成发声风格，例如“用清晰、圆润、自然的普通话说话，语速适中，表达连贯流畅。”，空字符串使用模型默认风格。它与简洁/详细模式的任务提示词分开，重启助手后生效；当前 1.7B CustomVoice Serena 已通过真人试听确认该风格比默认发声自然、流畅。

自选参考音色使用可选的 Qwen3-TTS 1.7B Base 8bit 模型，CustomVoice 不支持参考音频克隆。`speech/model_sources.json` 固定 Base 的来源和 revision；运行 `speech/.venv/bin/python speech/download_models.py --voice-clone` 显式安装。当前仍沿用 `mlx-audio==0.5.9`，不升级常驻服务依赖。

离线试听使用 `speech/.venv/bin/python speech/preview_voice_clone.py --reference /path/to/reference.wav --reference-text '参考录音的完整原文' --output runtime/voice-clone-preview`。可重复传 `--text` 指定试听句子，默认生成三句助手对白。脚本仅使用本地模型、标记输出为 AI 音色克隆、记录参考文件哈希与生成耗时，不播放声音，也不修改助手配置；输出目录必须为空以保留已有试听。语音清晰度、机器人 Opus 传输回听和主观音色相似度分别验收，不能用 ASR 正确率代替音色试听。参考原音、分离的人声、合成音频和排障环境只存入忽略的 `runtime/`。

## 安装与常驻运行

Mac Apple Silicon 使用两个隔离环境：`gateway/.venv` 运行网关、VAD 和控制器；`speech/.venv` 运行固定版本的 MLX、ASR 和 TTS。Hermes sidecar 复用它原有的 bootstrap 环境，不把语音依赖装进 Hermes。首次启动需加载模型，日常常驻以减少等待。

```sh
cd gateway
uv sync --extra assistant
cd ../speech
uv sync --python 3.12
uv run python download_models.py
```

模型来源和 revision 固定在 `speech/model_sources.json`，VAD 还校验 SHA-256。下载是显式安装动作；运行服务使用本地模型和 `HF_HUB_OFFLINE=1`，没有云语音后备。本机已将所选模型放进持久的 `runtime/models/`。

语音环境固定使用 `mlx-audio==0.5.9`。实测 0.6.3 的完整文字预填充路径，在当前普通话 CustomVoice 模型上产生与原文无关的语音；切换流式块大小或整句解码不能消除。模型权重哈希与来源一致，0.5.9 原生输入路径通过回归，因此不修改依赖包源码。升级前运行 `gateway/.venv/bin/python speech/verify_tts.py`：它对四句合成音频执行重采样、Opus 编解码和本地 ASR 回听，核对原文与转写，报告和音频保存在忽略的 `runtime/tts-verification/`。自动回听通过不能代替真人听感验收。

准备已有网关的 `gateway/.env`，复用原来的 `STACKCHAN_TOKEN`。按 [Hermes 接入说明](../integrations/hermes/README.md) 确认原生接口扩展已生效，再运行：

```sh
python3 integrations/hermes/setup_local.py \
  --hermes-source /path/to/hermes-source \
  --hermes-python /path/to/hermes-bootstrap-python \
  --device-id DEVICE_MAC \
  --session-key TELEGRAM_ROUTE_KEY \
  --install-service
```

安装脚本不会覆盖已有配置或服务定义。本机服务为 `ai.stackbridge.assistant`，登录时启动，退出后由 launchd 重启。配置、状态和日志分别在 `runtime/assistant.json`、`runtime/assistant-state.json`、`runtime/service.log`。模型、私有配置和运行数据不进入源码仓库。当前调试版默认 `debug_capture=true`，每轮原始音频和文字事件留在本机，便于自动回听、重放和定位问题；需要关闭完整音频留存时显式设为 `false` 并重启服务。

在助手空闲时修改配置，再用 `launchctl kill SIGTERM gui/$(id -u)/ai.stackbridge.assistant` 优雅重启。修改 plist 时须使用 bootout、bootstrap 重新加载，单纯重启不会重读 plist。

LAN WebSocket 和图片/PCM 服务沿用 8765、8766；回环地址另提供 MCP 8770 和控制 API 8771，复用原网关认证。不要同时启动占用相同 WebSocket 端口的第二个 stdio 网关。

```sh
gateway/.venv/bin/stackbridge-control --env-file gateway/.env status
gateway/.venv/bin/stackbridge-control --env-file gateway/.env tools
gateway/.venv/bin/stackbridge-control --env-file gateway/.env call get_status '{}'
gateway/.venv/bin/stackbridge-control --env-file gateway/.env text '有哪些会话'
```

Hermes 通过已有 terminal 工具调用上述入口，复用社区 MCP 的参数和队列，无需新增 Hermes 全局工具或复制网关凭证。语音提示给出入口并要求先查参数。当前提示词说明只使用屏幕、表情、声音、麦克风和摄像头；固件拒绝头部动作请求。

## 调试留存与回放依据

当前处于调试阶段，默认保存完整输入输出，不能只依赖播放帧数推断问题。`runtime/assistant-events.jsonl` 以 UTC ISO 时间、`trace_id`、设备、会话路由串起录音/VAD、ASR 原文与耗时、控制意图、发给 Hermes 的实际提示词、任务回执、最终原文和播报文字、取消结果、TTS 开始/完成/失败/打断。启动事件记录语音库版本、模型路径、语言和生成参数。状态查询同时返回 `last_tts`，包含具体文字、声音、耗时和文件路径。

每轮材料保存在 `runtime/debug/<trace_id>/`，目录权限 700，文件 600：

| 材料 | 用途 |
|---|---|
| `microphone.wav`、`microphone.opus-frames.bin`、`microphone.packets.jsonl` | 麦克风解码 PCM、解码前原始包与接收时序；中途打断和断线也保留已收到的部分 |
| `uploaded.wav` | 控制 API 上传的原始 PCM |
| `tts-<id>-generated.wav` 与同名 JSON | 工作进程实际生成的 PCM、输入文字/风格、参数、排队和生成耗时、结束原因；包括尚未送到机器人的部分 |
| `tts-<id>-synthesized.wav` | 播放协程实际取到的合成 PCM |
| `tts-<id>-sent.wav`、`.opus-frames.bin`、`.packets.jsonl` | 成功发出的原始包、发送时序及本地重新解码的 WAV；不代表机器人扬声器现场录音 |

原始音频当前不自动删除；文字事件滚动保留最多约 100 MB。凭证、认证头和模型二进制不写入事件。JSONL 可按时间或追踪编号直接筛选，对应 WAV 可离线转写或试听。包文件是“四字节大端长度 + 原始 Opus 包”的序列，`stackchan_mcp.assistant.journal.read_opus_packets` 可直接读取并交给已有 Opus 解码器，无需重录。

短句生成量按文字长度限制，最短预算为 64 个 12.5 Hz 音频 token（约 5.12 秒）；耗尽预算记录 `generation_limit` 并停止播报，任务结果仍留在会话。该限制用于阻止短提示长时间失控，不能据此宣称已解决所有发音或语种漂移问题。

## 接口与验证

以下控制接口需要原有 Bearer token：

- `GET /status`：当前状态、路由和延迟。
- `POST /text`：接受 `{"text":"指令"}`。
- `POST /listen`：接受 `{}`，请求设备开启录音。调试版默认归档该轮录音，并在 `last_audio.diagnostic_audio` 返回路径；关闭 `debug_capture` 后仍可显式传 `{"diagnostic":true}` 单独保存下一次录音。正在录音时返回 409。
- `POST /audio`：有界的 16 kHz 单声道 PCM16 little-endian；头部为 `Content-Type: audio/pcm`、`X-Sample-Rate: 16000`。

音频上传与设备录音共用 VAD、ASR 和指令处理路径。写入返回 202 后查询实际状态，不自动重发有副作用的指令。

```sh
cd gateway
uv run --extra assistant pytest
uv run --extra assistant ruff check . ../integrations/hermes ../speech/download_models.py
cd ..
gateway/.venv/bin/python integrations/hermes/verify_runtime.py --run
gateway/.venv/bin/python integrations/hermes/verify_runtime.py --run --acoustic
gateway/.venv/bin/python integrations/verify_acoustic.py --run --activation control --rounds 3
```

实机脚本需要 `runtime/fixtures/` 中的固定录音和同路由的“StackBridge验收-自动跟随原型”测试会话。它在新建的验收会话中查询真实硬件，运行一次可取消的本机等待任务，最后切回原会话。报告在 `runtime/live-verification.json`；固定录音不代表真人麦克风验收，也不代表手机界面已经人工确认。

2026-11-01 触摸版真实麦克风自动联调已通过：闲置 16 秒后的首句新建、Hermes 实际调用硬件工具、Serena 结果播报、长任务进度提示、语音取消实际运行进程、语音切换，以及恢复原会话。新建和切换后的原生 Telegram 路由均一致。该轮新建指令 ASR 约 0.62 秒、TTS 首段 PCM 约 0.47 秒；取消样本从测试播放开始到确认约 6.88 秒，包含实际播放、录音结束检测、ASR 和确认播报，不能作为性能分位数或与直接上传音频的耗时混比。

`verify_runtime.py` 默认上传固定录音；加 `--acoustic` 会经 Mac 扬声器、机器人真实麦克风验证语音新建、切换和取消实际进程。`verify_acoustic.py --activation control` 调用与屏幕轻点相同的 `StartListening` 入口，验证真实麦克风识别和播报打断。声学检查还确认轻点后不说话时，设备提示音及当时的房间底噪没有进入 ASR 或提交任务。两者结束时恢复电脑音量、静音状态及原 Hermes 路由。报告分别在 `runtime/live-verification.json` 和 `runtime/acoustic-verification.json`；它们不会模拟实际手指接触屏幕。

历史硬件及唤醒实验脚本仍保留，但不作为当前触摸版验收入口。测试中的失败不计为通过。

真人开口后的识别、主观听感、屏幕触摸手感和手机显示仍待人工验收。语音唤醒、点头转头已暂停；全双工语音、WireGuard 和音色克隆尚未在这一版实现。
