# Asynchronous Intent Routing Engine

面向家庭环境的异步意图路由引擎。系统采用“端侧快速落域 + 云端实时语音 + LLM Agent + Skills/MCP 工具层”的混合架构：端侧负责唤醒、ASR、轻量 NLU、Home Assistant 本地控制、播放和打断；云端负责实时语音模型、复杂规划、多轮推理、技能扩展和跨服务工具调用。

## 新架构目标

1. **迁移到家庭环境**：以 Home Assistant 作为家庭设备、实体状态和服务调用的统一控制面。
2. **端侧优先响应**：灯光、空调、窗帘等明确家庭控制命令在端侧完成 ASR/NLU 后直接调用 Home Assistant，避免每次都上云。
3. **Omni 负责实时语音体验**：Gemini Live / Omni 模型负责低延迟语音输入输出、barge-in、闲聊和最终播报，不承担所有复杂规划。
4. **LLM Agent 负责复杂任务**：模糊、多步、需要查状态或需要追问的任务进入 LLM-driven agent loop。
5. **Skills/MCP 负责能力扩展**：Home Assistant、MQTT、系统动作、外部 API 和未来 MCP server 统一抽象为 Tool/Skill，由 AIR 执行和审计。
6. **协议和实现解耦**：公共协议和意图结果放在 `common`，云端和端侧通过事件协议交互。

## 总体架构蓝图

```mermaid
graph TD
    %% 定义样式
    classDef edgeNode fill:#e1f5fe,stroke:#03a9f4,stroke-width:2px,color:#000
    classDef gateway fill:#f3e5f5,stroke:#9c27b0,stroke-width:2px,color:#000
    classDef engine fill:#e8f5e9,stroke:#4caf50,stroke-width:2px,color:#000
    classDef model fill:#fff3e0,stroke:#ff9800,stroke-width:2px,color:#000
    classDef external fill:#eceff1,stroke:#607d8b,stroke-width:1px,stroke-dasharray: 5 5,color:#000

    subgraph "1. Home Edge Node (家庭端设备)"
        direction TB
        Mic(麦克风采集 <br/> 16kHz/24kHz) --> Wake[唤醒词 / 会话模式]
        Wake --> VAD[VAD 状态机 <br/> 端点检测]
        VAD --> ASR[端侧 ASR]
        ASR --> NLU[端侧 Fast NLU <br/> 意图分类 / 槽位抽取]
        NLU --> |高置信家庭控制| LocalHA[本地 Home Assistant 调用]
        NLU --> |低置信 / 闲聊 / 复杂任务| Encoder[编解码 <br/> Opus/PCM 或文本提交]
        
        Jitter[Jitter Buffer <br/> 平滑网络抖动] --> Decoder[音频解码]
        Decoder --> Speaker(本地播放器)
        
        VAD -.-> |"打断判定 (播放时说话)"| BargeIn[清空 Jitter Buffer <br/> 发送 client.interrupt]
    end
    class Mic,Wake,VAD,ASR,NLU,LocalHA,Encoder,Jitter,Decoder,Speaker,BargeIn edgeNode

    subgraph "2. Cloud Gateway (云端网关)"
        direction LR
        WS[WebSocket 长连接] --> Auth[鉴权 & Session绑]
        Auth --> LB[负载均衡]
    end
    class WS,Auth,LB gateway

    subgraph "3. Cognitive Engine (认知流引擎)"
        direction TB
        ConnMgr[Connection Manager]
        AsyncQueue[(双向 Async Queue <br/> 接收/发送解耦)]
        Context[动态上下文注入 <br/> System Prompt, 家庭状态等]
        RoutePolicy[Route Policy <br/> fast / agent / chat]
        FastLoop[Fast Control Loop <br/> 确定性低延迟控制]
        AgentLoop[LLM Agent Loop <br/> plan / tool / observe / final]
        SkillRegistry[Skill Registry / Tool Executor <br/> Home Assistant / MQTT / MCP]
        
        ConnMgr <--> AsyncQueue
        AsyncQueue --> Context
        Context --> RoutePolicy
        RoutePolicy --> FastLoop
        RoutePolicy --> AgentLoop
        FastLoop --> SkillRegistry
        AgentLoop --> SkillRegistry
    end
    class ConnMgr,AsyncQueue,Context,RoutePolicy,FastLoop,AgentLoop,SkillRegistry engine

    subgraph "4. Cloud Cognitive Backend (云端认知后端)"
        Omni((Realtime Voice Backend <br/> Gemini Live / Omni))
        Planner((Planner LLM Backend <br/> Gemini / OpenAI / Qwen / Ollama))
        Cascaded((Cascaded Voice Backend <br/> ASR + LLM + TTS))
    end
    class Omni,Planner,Cascaded model

    HA((Home Assistant <br/> 状态查询 / 服务调用))
    MCP((MCP Servers <br/> Files / Web / Calendar / Custom))
    API((外部系统 API <br/> 天气、百科、日程))
    class API,MCP external
    class HA external

    %% 跨层数据流转
    Encoder -- "input_audio_buffer.append / input_text_buffer.commit" --> WS
    LocalHA -- "本地服务调用" --> HA
    BargeIn -- "client.interrupt \n 强制中断信号" --> WS
    WS -- "response.audio.delta \n 下行音频流" --> Jitter
    WS -- "response.text.delta \n 下行字幕流" --> Speaker
    
    LB <--> ConnMgr
    
    RoutePolicy -- "闲聊 / 实时语音" --> Omni
    RoutePolicy -- "复杂规划" --> Planner
    Omni -- "流式返回 Audio / Text / Tool" --> AsyncQueue
    Planner -- "plan / tool choice / final text" --> AgentLoop
    AgentLoop -- "final text" --> Omni
    
    %% 打断与工具调用控制流
    AsyncQueue -.-> |"截断指令 (打断模型)"| Omni
    SkillRegistry <--> |"控制家庭设备"| HA
    SkillRegistry <--> |"MCP 工具"| MCP
    SkillRegistry <--> |"执行第三方服务"| API
    SkillRegistry -.-> |"Observation / Tool Result"| AgentLoop
```

## 模块边界

### `air_engine/common`

公共协议和领域类型。当前包含：
- `ClientEventType`：端侧上行事件，如 `session.update`、`input_audio_buffer.append`、`client.interrupt`。
- `ServerEventType`：云端下行事件，如 `response.created`、`response.audio.delta`。
- `SessionContext`：会话上下文，后续用于注入家庭 ID、用户 ID、语言、系统提示词和 Home Assistant 状态。
- `IntentResult`：端侧 NLU 输出，包括意图名、置信度、槽位和推荐路由。
- `IntentRequest`：统一意图请求，归一化为 `domain`、`action`、`arguments` 和 `target`，用于承接端侧 NLU、云端 Tool Call、外部适配器等不同来源。

### `air_engine/cloud`

云端能力，拆成四个子域：
- `gateway`：预留给鉴权、路由、连接入口和负载均衡适配。
- `engine`：会话生命周期、双向队列、中断、上下文注入和工具调用编排。
- `agent`：云端任务编排层。当前实现的是确定性 `FastHomeControlLoop` 雏形，后续会扩展为 LLM-driven agent loop。
- `skills`：技能注册表和工具执行层，当前提供 `ToolSpec`、`SkillRegistry`、`ToolExecutor` 和 Home Assistant skill adapter；后续接 MQTT、System、外部 API 和 MCP。
- `models`：云端认知后端适配层。当前支持 `MockStreamingBackend`、级联式 `ASR -> LLM -> TTS` 骨架和 Gemini Live 原生音频后端骨架。
- `home_assistant`：Home Assistant REST/WebSocket API 客户端和工具路由。

### `air_engine/edge`

端侧能力，面向家庭音箱、树莓派、N100 主机或其他本地设备：
- `audio`：VAD、Jitter Buffer、编解码、录音和播放。
- `wake`：唤醒词后的会话状态，区分睡眠、命令和闲聊模式。
- `asr`：端侧 ASR 适配层，当前提供 `MockAsr`，后续可接入 faster-whisper、Sherpa-ONNX、Paraformer 等。
- `nlu`：端侧快速意图分类和槽位抽取，用于明确家庭控制。
- `home_assistant`：端侧本地 Home Assistant 客户端，低延迟执行服务调用。
- `mqtt`：端侧 MQTT 客户端，用于本地局域网设备、DIY 控制器和非 Home Assistant 自动化。
- `system`：端侧系统动作客户端，只允许执行显式白名单里的固定命令，用于本地脚本、桌面自动化和设备命令。
- `router`：端侧本地意图路由，当前支持 Home Assistant、MQTT 和系统白名单动作，后续扩展更多控制域。
- `tts`：端侧 TTS 适配层，当前提供控制台 Mock。
- `client`：连接云端网关的 WebSocket 客户端。
- `runtime`：端侧运行时，编排唤醒、ASR、NLU、本地执行、云端兜底、播放、打断、网络连接和重连。

## 端侧快速落域路径

家庭控制不应该默认走云端大模型。端侧先完成 ASR 和轻量 NLU，当置信度达到 `0.85` 以上时先归一化为 `IntentRequest`，再交给本地路由器执行：

```text
麦克风 -> 唤醒/VAD -> 端侧 ASR -> Fast NLU -> IntentRequest -> Local Router -> 本地执行 -> 本地 TTS
```

典型命令：
- “打开客厅灯” -> `light.turn_on`
- “关闭卧室灯” -> `light.turn_off`
- “打开空调” -> `climate.turn_on`

当端侧识别为空、置信度不足、涉及多轮推理或明显闲聊时，才进入云端兜底：

```text
端侧 ASR 文本或音频 -> Cloud Gateway -> Cognitive Engine -> Cloud Cognitive Backend -> Tool Router
```

核心协议不直接绑定 Home Assistant 或 Wyoming。Home Assistant、Wyoming、MQTT、HTTP API、系统脚本和闲聊模型都应作为输入/输出或工具适配层接入；AIR 自己的主路径保持“异步意图路由”抽象：

```text
IntentRequest
  domain: home_assistant | mqtt | system | chat | external_api | unknown
  action: call_service | publish | run | ask | search | ...
  arguments: {...}
  target: local | cloud | reject
```

MQTT 本地控制使用环境变量配置：

```bash
export MQTT_HOST="127.0.0.1"
export MQTT_PORT="1883"
export MQTT_USERNAME=""
export MQTT_PASSWORD=""
export MQTT_CLIENT_ID="air-edge"
```

当前本地 MQTT 路由支持：

```text
IntentRequest(domain=mqtt, action=publish, arguments={topic, payload, qos, retain})
```

系统动作必须通过白名单配置，不允许从意图里直接传任意 shell 命令：

```bash
export AIR_SYSTEM_ACTIONS='{
  "screen_off": {"command": ["xset", "dpms", "force", "off"], "timeout_seconds": 3},
  "say_ready": {"command": ["printf", "ready"], "timeout_seconds": 1}
}'
```

当前本地系统路由支持：

```text
IntentRequest(domain=system, action=run, arguments={name, arguments})
```

## 云端模型后端策略

云端模型层不绑定单一模型形态。AIR 协议层统一处理音频、文本、工具调用和打断；模型后端可以替换为两类实现：

```text
StreamingCognitiveBackend
  ├── GeminiLiveBackend       # 原生多模态音频：audio/text -> Gemini Live -> audio/text/tool
  └── CascadedVoiceBackend    # 级联链路：ASR -> LLM -> TTS
```

近期重点实现 Gemini Live API 链路，因为它和 AIR 的实时音频、barge-in、工具调用目标最匹配。Google 官方 Live API 文档说明其输入支持 16kHz little-endian PCM，输出为 24kHz little-endian PCM，并通过有状态 WebSocket 工作；也支持 barge-in、tool use、transcription、proactive audio 和 affective dialog。

同时保留 `ASR -> LLM -> TTS` 后端，因为它更容易调试和替换：

```text
Cloud ASR     faster-whisper / sherpa-onnx / cloud STT
Cloud LLM     Gemini / OpenAI / Qwen / Ollama
Cloud TTS     Piper / Edge TTS / CosyVoice / cloud TTS
```

后端通过环境变量选择：

```bash
export AIR_CLOUD_BACKEND="mock"          # 默认，本地协议验证
export AIR_CLOUD_BACKEND="cascaded"      # ASR -> LLM -> TTS 骨架
export AIR_CLOUD_BACKEND="gemini_live"   # Gemini Live 原生音频
```

Gemini Live 后端配置：

```bash
export GEMINI_API_KEY="<api-key>"
export GEMINI_LIVE_MODEL="gemini-live-2.5-flash-preview-native-audio"
export GEMINI_LIVE_RESPONSE_MODALITY="AUDIO"
export AIR_SYSTEM_PROMPT="你是 AIR 家庭助手。家庭控制必须优先使用工具。"
export AIR_CLOUD_TOOL_GATE="1"
export AIR_LLM_AGENT_ENABLED="1"
export AIR_PLANNER_BACKEND="gemini"
export GEMINI_PLANNER_MODEL="gemini-3.1-flash-lite"
export GEMINI_PLANNER_TEMPERATURE="0.1"
```

`AIR_CLOUD_TOOL_GATE` 默认开启。它当前启用的是第一版 **确定性 FastHomeControlLoop**，不是完整 LLM agent：云端收到明确家庭控制文本时，先用 Fast NLU 判断目标技能，再按 `search_entities -> call_service` 的步骤调用 Home Assistant 工具，最后把工具结果交给 Gemini Live 生成自然语言/语音回复。这样控制路径不依赖大模型是否稳定选择 function call。

复杂、模糊、多步、需要查多个状态或需要追问的任务会进入 **LLM-driven AgentLoop**。当前已加入 `LLMAgentLoop`、`Planner` 接口和 `GeminiPlanner` adapter；设置 `AIR_LLM_AGENT_ENABLED=1` 且 `AIR_PLANNER_BACKEND=gemini` 后，未命中 fast path 的文本会由 `gemini-3.1-flash-lite` 规划下一步 tool/final action。

Planner 的输出不是直接执行。`LLMAgentLoop` 会先做一层本地归一化和审计：例如 `home_assistant.search_entities` 漏填 `domain` 时，会根据用户文本把“灯”补成 `domain=light`，把“空调/温度”补成 `domain=climate`，并补齐默认 `limit`。这层逻辑用于降低模型漏参导致的误搜，例如避免“书房灯状态”误命中 Home Assistant 的 `button.*` 亮度按钮。

```text
user text
-> RoutePolicy
-> Planner LLM
-> ToolExecutor / SkillRegistry / MCP
-> observation
-> repeat max_steps
-> final answer
-> voice.output_text log
-> Gemini Live / TTS 严格播报
```

因此 Omni 模型不承担全部 agent 能力。Omni 负责实时语音、打断和最终播报；Planner LLM 负责复杂规划；AIR 的 Skill/Tool 层负责权限、参数校验、执行和审计。对于已经由 Agent 得到的最终文本，服务端会记录 `voice.output_text`，并把文本包装成严格朗读指令交给 Gemini Live，尽量保证日志里的结果和实际语音播报一致。

## 云端路由与 Agent 策略

AIR 云端按任务复杂度分流：

```text
RoutePolicy
  ├── FastHomeControlLoop
  │   ├── 无 LLM
  │   ├── 确定性 NLU + 工具执行
  │   └── 适合：打开书房灯、关闭客厅灯
  │
  ├── LLMAgentLoop
  │   ├── Planner LLM
  │   ├── plan -> tool -> observe -> final
  │   └── 适合：模糊、多步、条件判断、需要追问
  │
  └── Chat / Voice
      ├── Gemini Live / Omni
      └── 适合：闲聊、解释、最终语音回复
```

当前已实现的是 `FastHomeControlLoop` 雏形。它没有本地 LLM，依靠规则/NLU/工具结果推进步骤，可展示和审计；它不会替代未来的 LLM agent。

当前 `LLMAgentLoop` 已有骨架：

```text
Planner.next_action(user_text, observations, available_tools)
-> PlannerAction.tool(...)
-> normalize/search params/domain
-> ToolExecutor.handle_tool_call(...)
-> observation
-> PlannerAction.final(...)
```

当前已接入 `GeminiPlanner`，通过普通文本 `generate_content` 调用 `gemini-3.1-flash-lite`，要求模型只返回结构化 JSON action：

```json
{"kind":"tool","tool_name":"home_assistant.search_entities","arguments":{"query":"书房灯","domain":"light"}}
```

或：

```json
{"kind":"final","final_text":"书房灯当前不可用。"}
```

后续可以继续增加 OpenAI / Qwen / Ollama planner adapter，而不改 `LLMAgentLoop`。

Agent 轨迹通过服务端日志输出：

```text
fast_home_control.trace step=1 event=start
fast_home_control.trace step=2 event=route
fast_home_control.trace step=3 event=search_entities
agent.tool_call name=home_assistant.search_entities
agent.tool_result name=home_assistant.search_entities
fast_home_control.trace step=4 event=resolved_target
fast_home_control.trace step=5 event=call_service
agent.tool_call name=home_assistant.call_service
agent.tool_result name=home_assistant.call_service
fast_home_control.trace step=6 event=finish
```

LLM Agent 路径会额外输出 planner 和工具执行细节：

```text
llm_agent.trace event=start
gemini_planner.raw text={"kind":"tool",...}
llm_agent.trace event=planner_action
llm_agent.trace event=planner_action_normalized
llm_agent.tool_call name=home_assistant.search_entities args={'query':'书房灯','domain':'light','limit':5}
llm_agent.tool_result name=home_assistant.search_entities result=...
llm_agent.voice_final_text text=...
voice.output_text route=llm_agent text=...
```

## 唤醒词与闲聊模式

家庭场景建议采用 **唤醒词 + 短时连续会话窗口**：

- 默认处于 `sleeping`，只监听唤醒词，不上传普通环境音。
- 唤醒后进入 `command`，优先走端侧快速落域，适合“开灯/关灯/调温度”等明确命令。
- 如果用户说“陪我聊会儿”“继续聊天”等，切换到 `chitchat`，后续多轮更倾向云端复杂认知。
- 会话空闲超过超时时间后回到 `sleeping`。

这样比纯闲聊常驻更稳：隐私边界清楚、误触发少、成本低；又比每句话都要唤醒更自然，因为唤醒后有一段连续对话窗口。

当前端侧唤醒词已抽象为 `WakeWordDetector`：

- `DisabledWakeWordDetector`：默认关闭唤醒词，适合开发时由外部手动唤醒。
- `ManualWakeWordDetector`：测试辅助实现，可手动 arm 后触发一次唤醒。
- `OpenWakeWordDetector`：openWakeWord 适配器，适合开源优先方案，需要安装 `openwakeword` 和模型文件。
- `PorcupineWakeWordDetector`：Picovoice Porcupine 适配器，适合产品化中文唤醒词和低功耗端侧设备，需要 `pvporcupine`、AccessKey 和关键词模型。

唤醒词只在 `sleeping` 状态持续运行。唤醒后进入 `command` 或 `chitchat`，再启用 VAD 端点检测、端侧 ASR 和意图路由。

端侧音频循环由 `EdgeAudioLoop` 编排：

```text
PCM Frame -> WakeWordDetector -> WakeSession -> VadDetector -> UtteranceBuffer -> Edge ASR -> Fast NLU
```

---

## 端侧 ASR 策略

ASR 保持可插拔。当前默认是 `MockAsr`，已增加 `FasterWhisperAsr` 作为第一版真实端侧 ASR 适配器。

推荐落地顺序：

```text
MockAsr -> FasterWhisperAsr(tiny/base int8) -> Sherpa-ONNX ASR
```

`whisper-tiny` 可用于第一版短句家控 Demo，尤其是 N100、x86 小主机或带 GPU 的端侧设备。为了降低 CPU 和内存占用，建议通过 `faster-whisper` 使用 CTranslate2 和 int8：

```python
from air_engine.edge.asr import FasterWhisperAsr

asr = FasterWhisperAsr(
    model_size_or_path="tiny",
    device="cpu",
    compute_type="int8",
    language="zh",
)
```

如果目标设备是树莓派或更弱的 ARM 设备，后续优先评估 Sherpa-ONNX，让 VAD、KWS 和 ASR 尽量统一在同一套端侧推理栈里。

## 核心机制：全双工与自然打断 (Barge-in)

打断是实时流架构中体验最关键的一环：
1. **端侧判定**：设备正在播放云端返回音频时，VAD 突然检测到用户开始说话（SPEAKING）。
2. **端侧动作**：立刻清空本地音频播放队列（Jitter Buffer）停止播放，并向云端发送控制帧 `{"type": "client.interrupt"}`。
3. **云端动作**：认知引擎收到中断信号，立刻切断/清空向端侧下发音频的 Async Queue，并向云端认知后端发送截断指令，对齐上下文记忆。

---

## 端侧 VAD 策略

VAD（Voice Activity Detection，语音活动检测）采用端侧优先策略。硬件麦克风、阵列、AEC、降噪和增益控制负责提供更干净的 PCM 输入；是否有人说话、何时端点结束、是否触发播放打断，优先由端侧算法判断。

当前实现拆成两层：

- `VadDetector`：检测器接口，输入 PCM16 mono 音频帧和采样率，输出是否有人声。
- `VadStateMachine`：状态机，将检测结果转换为 `SILENCE`、`SPEAKING`、`MAYBE_END`。

已提供两个检测器：

- `EnergyVadDetector`：无依赖能量阈值实现，用于本地开发、单元测试和安静环境兜底。
- `WebRtcVadDetector`：WebRTC VAD 适配器，适合第一版真实端侧检测；需要安装兼容包，例如 `webrtcvad-wheels`。

推荐演进路径：

```text
EnergyVadDetector -> WebRtcVadDetector -> Silero/Sherpa-ONNX VAD
```

端云分工保持明确：端侧负责低延迟 VAD、端点检测和 barge-in；云端只接收 `client.interrupt` 事件并停止模型输出。这样可以避免把实时打断建立在网络往返上，也能减少环境音上传。

---

## 开发 PC 音频测试

Linux 开发机可先使用系统 ALSA 工具验证耳机和麦克风，不需要额外 Python 音频依赖。当前提供 `pc_audio_test.py`：

```bash
# 列出录音和播放设备
python pc_audio_test.py devices

# 播放 0.4 秒测试音
python pc_audio_test.py beep --duration 0.4 --volume 0.15

# 监听 2 秒麦克风输入，打印 RMS 和能量 VAD 判断
python pc_audio_test.py listen --duration 2 --rms-threshold 500

# 使用 WebRTC VAD 监听麦克风输入
/home/luo/pyvenv/base/bin/python pc_audio_test.py listen --duration 2 --vad webrtc --webrtc-aggressiveness 2

# 录制 1.5 秒麦克风音频并回放
python pc_audio_test.py loopback --duration 1.5
```

默认使用 ALSA `default` 设备。需要指定设备时可传入：

```bash
python pc_audio_test.py listen --input-device hw:0,0
python pc_audio_test.py beep --output-device hw:0,0
```

当前开发机如果 PipeWire 只显示 `Dummy Output`，可以绕过 PipeWire，直接使用 ALSA PCH 模拟声卡：

```bash
/home/luo/pyvenv/base/bin/python pc_audio_test.py listen --input-device plughw:0,0 --duration 5 --vad webrtc
/home/luo/pyvenv/base/bin/python pc_audio_test.py beep --output-device plughw:0,0 --duration 0.4 --volume 0.12
/home/luo/pyvenv/base/bin/python pc_audio_test.py loopback --input-device plughw:0,0 --output-device plughw:0,0 --duration 3
```

如果麦克风 RMS 长时间接近 `32768`，说明录音增益过高，可以先降低声卡 capture 增益：

```bash
amixer -c 0 sset 'Capture' 35% cap
amixer -c 0 sset 'Front Mic Boost' 0
amixer -c 0 sset 'Rear Mic Boost' 0
```

USB 全向麦克风当前识别为 `Jabra SPEAK 410 USB`，ALSA 输入/输出设备名为：

```text
plughw:CARD=USB,DEV=0
```

可直接用于本地测试：

```bash
python pc_audio_test.py listen --input-device plughw:CARD=USB,DEV=0 --duration 5 --vad webrtc
python pc_audio_test.py beep --output-device plughw:CARD=USB,DEV=0 --duration 0.4 --volume 0.12
python pc_audio_test.py loopback --input-device plughw:CARD=USB,DEV=0 --output-device plughw:CARD=USB,DEV=0 --duration 3
```

如果 USB 麦克风输入偏小，可提高它的 capture 音量：

```bash
amixer -c 2 sset 'Mic' 80% cap
```

---

## 开发 PC 端侧语音循环

`pc_voice_loop.py` 用于在开发 PC 上跑端侧主链路：

```text
ALSA Mic -> WakeSession -> VAD -> UtteranceBuffer -> ASR -> Fast NLU -> Local Router / Cloud Fallback
```

默认使用 USB 全向麦克风、手动唤醒一次、Mock ASR 文本“打开客厅灯”，适合先验证音频端点和本地路由：

```bash
python pc_voice_loop.py \
  --input-device plughw:CARD=USB,DEV=0 \
  --asr mock \
  --mock-text "打开客厅灯" \
  --no-cloud-fallback \
  --max-utterances 1
```

接入 `faster-whisper` 后可做真实短句识别：

```bash
python pc_voice_loop.py \
  --input-device plughw:CARD=USB,DEV=0 \
  --asr faster-whisper \
  --whisper-model tiny \
  --whisper-compute-type int8 \
  --language zh \
  --no-cloud-fallback \
  --max-utterances 1 \
  --vad-debug
```

脚本默认打印关键调试线：

```text
[asr:text] 端侧 ASR 识别文本
[route] intent=... target=local|cloud|reject domain=... action=...
[cloud:tool] ...
[cloud:audio] first chunk
```

连接云端 Gemini Live 后端时，`pc_voice_loop.py` 会打印云端文本/工具事件，并把 `response.audio.delta` 按 Gemini Live 的 24kHz PCM 输出到本机播放器。开发 PC 上建议输入用 USB 麦克风的 `plughw`，输出用 `default`，让 PipeWire/ALSA 处理录放并发：

```bash
python pc_voice_loop.py \
  --input-device plughw:CARD=USB,DEV=0 \
  --output-device default \
  --output-sample-rate 24000 \
  --asr mock \
  --mock-text "给我讲个笑话" \
  --max-utterances 1
```

如果只想看字幕/工具事件，不播放云端音频：

```bash
python pc_voice_loop.py \
  --input-device plughw:CARD=USB,DEV=0 \
  --asr mock \
  --mock-text "给我讲个笑话" \
  --no-play-cloud-audio \
  --max-utterances 1
```

如果只想测云端模型、提示词、工具调用或音频输出，不经过麦克风/VAD/ASR，可直接发送文本到 `main.py` 的 WebSocket：

```bash
python cloud_text_test.py "给我讲个短笑话，一句话说完" \
  --output-device default \
  --output-sample-rate 24000
```

控制类文本会先经过 FastHomeControlLoop：

```bash
python cloud_text_test.py "打开客厅灯" \
  --output-device default
```

如果用户说“打开书房灯”，当前 FastHomeControlLoop 会先调用 `home_assistant.search_entities(query="书房灯", domain="light")`。如果只有一个候选，或最高分候选明显领先，会继续调用 `home_assistant.call_service`；如果没有候选或候选不明确，则停止执行并让模型说明需要更明确的目标。

---

## Home Assistant 接入方式

云端通过环境变量读取 Home Assistant 配置：

```bash
export HOME_ASSISTANT_URL="http://homeassistant.local:8123"
export HOME_ASSISTANT_TOKEN="<long-lived-access-token>"
```

当前预留了四个工具入口：
- `home_assistant.get_states`：获取 Home Assistant 全量实体状态。
- `home_assistant.get_state`：获取单个 Home Assistant 实体状态。
- `home_assistant.search_entities`：按中文名称、区域或 entity_id 搜索实体，用于把“书房灯”解析为真实 `entity_id`。
- `home_assistant.call_service`：调用 Home Assistant 服务，例如 `light.turn_on`、`climate.set_temperature`。

模型 Function Calling、FastHomeControlLoop 或 LLM AgentLoop 只需要输出上述工具名和参数，`HomeAssistantToolRouter` 会负责转发到 Home Assistant。`home_assistant.call_service` 当前要求 `service_data` 包含 `entity_id`、`area_id` 或 `device_id`。

`LLMAgentLoop` 会在执行 planner action 前做 Home Assistant 参数归一化。当前已支持按自然语言推断常见 domain：
- 灯、台灯、筒灯、射灯、light -> `light`
- 空调、温度、制冷、制热、climate -> `climate`
- 窗帘、卷帘、cover -> `cover`
- 开关、插座、switch -> `switch`
- 传感器、sensor -> `sensor`

这样 planner 即使只返回 `{"query":"书房灯"}`，执行前也会被补成 `{"query":"书房灯","domain":"light","limit":5}`，避免跨 domain 候选污染后续推理。

## 文件架构

```text
.
├── main.py
├── requirements.txt
├── README.md
└── air_engine
    ├── common
    │   ├── intents.py
    │   └── protocol.py
    ├── cloud
    │   ├── app.py
    │   ├── agent
    │   │   ├── fast_home_control.py
    │   │   ├── loop.py
    │   │   └── router.py
    │   ├── engine
    │   │   ├── connection_manager.py
    │   │   └── session.py
    │   ├── home_assistant
    │   │   ├── client.py
    │   │   └── tools.py
    │   ├── models
    │   │   ├── factory.py
    │   │   └── gemini_live.py
    │   └── skills
    │       ├── executor.py
    │       ├── home_assistant.py
    │       ├── registry.py
    │       └── types.py
    └── edge
        ├── audio
        │   ├── jitter_buffer.py
        │   └── vad.py
        ├── asr
        │   ├── base.py
        │   └── mock_asr.py
        ├── client
        │   └── gateway_client.py
        ├── home_assistant
        │   └── local_client.py
        ├── nlu
        │   └── intent_classifier.py
        ├── runtime
        │   └── home_device.py
        ├── tts
        │   ├── base.py
        │   └── console_tts.py
        └── wake
            └── session_mode.py
```

## 快速启动

当前版本实现了一个基础的 FastAPI WebSocket 服务端，带有模拟的流式大模型响应以及完整的打断逻辑测试。

### 1. 安装依赖
```bash
pip install -r requirements.txt
```

当前开发机建议使用已有基础虚拟环境：

```bash
/home/luo/pyvenv/base/bin/python -m pip install -r requirements.txt
```

### 2. 启动服务
```bash
python main.py
```

服务将在 `ws://0.0.0.0:8000/ws` 启动，可以接收并处理端侧发送的 JSON/Audio 控制协议。

---

## 开发计划 (Roadmap)

本项目采用敏捷迭代的方式进行开发，分为以下几个关键阶段：

### Phase 1: 基础网关与协议验证 (当前阶段)
- [x] 搭建基于 FastAPI 和 WebSockets 的核心网关。
- [x] 设计并实现基于异步双向队列 (Async Queue) 的全双工通信架构。
- [x] 实现并验证客户端/服务端的基础 JSON 控制协议与 Audio Base64 数据流收发。
- [x] 实现 Mock LLM 响应生成器，模拟流式吐字延迟与音频下发。
- [x] 完成核心的自然打断 (Barge-in) 逻辑测试（清空队列与事件中断）。

### Phase 2: 家庭端侧引擎实现 (Home Edge Node)
- [x] 拆分端侧运行时、VAD、Jitter Buffer、Gateway Client 模块。
- [x] 增加端侧 ASR、Fast NLU、本地 Home Assistant、TTS、唤醒会话模块边界。
- [x] 完成端侧 Gateway Client 长连接、云端下行事件接收和文本兜底提交接口。
- [x] 建立 VAD 检测器接口、能量阈值实现和 WebRTC VAD 适配器。
- [x] 建立唤醒词检测器接口、openWakeWord/Porcupine 适配器和端侧音频循环骨架。
- [x] 增加 `faster-whisper` 端侧 ASR 适配器，支持 tiny/base int8 短句识别。
- [x] 建立统一 `IntentRequest` 路由模型和端侧 `LocalIntentRouter`，避免核心路径绑定 Home Assistant/Wyoming。
- [x] 增加端侧 MQTT 本地控制适配器，支持 `mqtt.publish` 路由。
- [x] 增加端侧系统白名单动作适配器，支持固定本地脚本/命令路由。
- [x] 增加开发 PC 端侧语音循环入口，串联 ALSA 输入、VAD、ASR、NLU 和本地路由。
- [ ] 开发生产级 Python/C++ 端侧客户端完整循环。
- [ ] 安装并联调真实唤醒词模型（openWakeWord、Porcupine 或 Sherpa-ONNX KWS）。
- [x] 安装并联调 `webrtcvad-wheels`，实现 WebRTC VAD 麦克风测试入口。
- [x] 安装并联调真实端侧 ASR（第一版 `faster-whisper` tiny/base int8，后续 Sherpa-ONNX）。
- [x] 实现开发 PC 麦克风录音与本地播放器测试入口（ALSA `arecord`/`aplay`）。
- [ ] 实现生产端侧麦克风录音与本地播放器适配（`sounddevice`/`pyaudio` 或设备原生 SDK）。
- [x] 实现 Jitter Buffer 缓冲池基础结构。
- [x] 完成端侧打断基础路径（检测到说话即刻清空 Jitter Buffer 并上报中断信号）。
- [ ] 建立 Home Assistant area/entity 映射，替换当前简化槽位映射。

### Phase 3: 认知流与大模型集成 (Cognitive Engine & Cloud Backends)
- [x] 拆分模型适配层和认知会话层。
- [x] 将云端模型层抽象为 `StreamingCognitiveBackend`，支持 mock、Gemini Live 和 ASR+LLM+TTS 两种真实形态。
- [x] 增加 Gemini Live API 后端骨架，作为当前优先多模态实时链路。
- [x] 增加 `CascadedVoiceBackend` 骨架，保留 ASR+LLM+TTS 可替换路径。
- [x] 联调 Gemini Live API 的真实文本输入与音频输出。
- [ ] 联调 Gemini Live API 的真实音频输入、转写和工具调用。
- [ ] 实现动态上下文组装机制（家庭状态、System Prompt、用户画像注入）。
- [x] 实现 Gemini Live Function Calling 解析、工具响应回传和 `response.tool_result` 调试事件。
- [x] 增加第一版 Python FastHomeControlLoop，明确家庭控制先走 `search_entities -> call_service`，再交给 Gemini 语音总结。
- [x] 增加 Home Assistant Tool Router 基础结构。
- [x] 增加 `home_assistant.search_entities`，支持从 HA states 中搜索实体候选。
- [x] 增加 `home_assistant.get_state`，支持 LLM Agent 查询单个实体状态。
- [x] 增加 `SkillRegistry` 和 `ToolExecutor`，统一 Home Assistant 工具入口，预留 MQTT、System、外部 API 和 MCP adapter。
- [x] 增加 LLM-driven AgentLoop 骨架、Planner 协议和 MockPlanner，支持 plan/tool/observe/final 的控制结构。
- [x] 接入 Gemini 文本 Planner adapter，使用 `gemini-3.1-flash-lite` 输出结构化 tool/final action。
- [x] 增加 LLM Agent 工具参数归一化，支持 Home Assistant 常见 domain 推断和默认 search limit。
- [x] 增加 `voice.output_text` 日志和 Agent final text 严格播报提示，便于对齐日志与实际语音输出。
- [ ] 增加 Weather Skill，先接入 Open-Meteo，实现 `weather.get_current` 和 `weather.get_forecast`。
- [ ] 将 Gemini Live function declarations 改为从 `SkillRegistry` 动态生成，使 Omni 直连工具和 LLM Agent 共用同一套 ToolSpec。
- [ ] 将 LLM Tool Call 进一步归一化为 `IntentRequest`，支持更严格的权限、追问和多步任务策略。
- [ ] 增加 MCP adapter，将 MCP server tools 暴露为 AIR ToolSpec。
- [ ] 完善真实的上下文截断（Truncation）逻辑，对齐大模型记忆与实际播放进度。

### Phase 4: 生产环境部署 (Production Readiness)
- [ ] 引入 Redis 维护跨节点的 Session 状态和连接管理。
- [ ] 增加身份鉴权机制。
- [ ] 支持 Opus 等高效音频编解码压缩，优化带宽占用。
- [ ] 压力测试与负载均衡 (Nginx/HAProxy) 配置。
