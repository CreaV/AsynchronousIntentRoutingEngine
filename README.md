# AIRE — Asynchronous Intent Routing Engine

面向家庭环境的异步意图路由引擎。系统主链路采用“端侧快速落域 + 端云 ASR 协调 + 文本 LLM Agent + Skills/MCP 工具层 + 端侧 TTS”的分层架构：端侧负责唤醒、VAD、快速 ASR、轻量 NLU、Home Assistant 本地控制、端侧 TTS 播放和打断；云端负责高质量 ASR、复杂规划、多轮推理、技能扩展和跨服务工具调用。Omni / Gemini Live 保留为实验性可选后端，不再作为主架构依赖。

## 新架构目标

1. **迁移到家庭环境**：以 Home Assistant 作为家庭设备、实体状态和服务调用的统一控制面。
2. **端侧优先响应**：灯光、空调、窗帘等明确家庭控制命令在端侧完成 ASR/NLU 后直接调用 Home Assistant，避免每次都上云。
3. **端云 ASR 协调**：网络差、短命令和高置信结果走端侧 ASR；网络好、长句、低置信和复杂语义走云端 ASR。
4. **文本 LLM Agent 负责复杂任务**：LLM 不直接处理音频，专注文本理解、规划、工具调用、追问和最终文本生成。
5. **端侧 TTS 负责确定性播报**：Agent final text 回到端侧 TTS 播报，避免 Omni 对播报内容二次改写。
6. **Skills/MCP 负责能力扩展**：Home Assistant、MQTT、系统动作、外部 API 和未来 MCP server 统一抽象为 Tool/Skill，由 AIRE 执行和审计。
7. **协议和实现解耦**：公共协议和意图结果放在 `common`，云端和端侧通过事件协议交互。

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
        ASR --> AsrRoute[ASR Route <br/> 置信度 / 网络 / 任务类型]
        AsrRoute --> |高置信短命令| NLU[端侧 Fast NLU <br/> 意图分类 / 槽位抽取]
        AsrRoute --> |低置信 / 长句 / 复杂语义| Encoder[编解码 <br/> Opus/PCM 音频提交]
        NLU --> |高置信家庭控制| LocalHA[本地 Home Assistant 调用]
        NLU --> |文本云端兜底| TextSubmit[文本提交]
        
        EdgeTTS[端侧 TTS <br/> final text -> audio] --> Jitter[Jitter Buffer <br/> 平滑播放]
        Jitter --> Speaker(本地播放器)
        
        VAD -.-> |"打断判定 (播放时说话)"| BargeIn[清空 Jitter Buffer <br/> 发送 client.interrupt]
    end
    class Mic,Wake,VAD,ASR,AsrRoute,NLU,LocalHA,Encoder,TextSubmit,EdgeTTS,Jitter,Speaker,BargeIn edgeNode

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
        CloudASR[Cloud ASR <br/> audio -> text]
        RoutePolicy[Route Policy <br/> fast / agent / chat]
        FastLoop[Fast Control Loop <br/> 确定性低延迟控制]
        AgentLoop[LLM Agent Loop <br/> plan / tool / observe / final]
        SkillRegistry[Skill Registry / Tool Executor <br/> Home Assistant / MQTT / MCP]
        
        ConnMgr <--> AsyncQueue
        AsyncQueue --> Context
        Context --> CloudASR
        CloudASR --> RoutePolicy
        Context --> RoutePolicy
        RoutePolicy --> FastLoop
        RoutePolicy --> AgentLoop
        FastLoop --> SkillRegistry
        AgentLoop --> SkillRegistry
    end
    class ConnMgr,AsyncQueue,Context,CloudASR,RoutePolicy,FastLoop,AgentLoop,SkillRegistry engine

    subgraph "4. Cloud Cognitive Backend (云端认知后端)"
        CloudAsrModel((Cloud ASR Backend <br/> Gemini STT / Whisper / Paraformer))
        Planner((Planner LLM Backend <br/> Gemini / OpenAI / Qwen / Ollama))
        Omni((Optional Omni Backend <br/> Gemini Live / Realtime Voice))
    end
    class CloudAsrModel,Planner,Omni model

    HA((Home Assistant <br/> 状态查询 / 服务调用))
    MCP((MCP Servers <br/> Files / Web / Calendar / Custom))
    API((外部系统 API <br/> 天气、百科、日程))
    class API,MCP external
    class HA external

    %% 跨层数据流转
    Encoder -- "input_audio_buffer.append" --> WS
    TextSubmit -- "input_text_buffer.commit" --> WS
    LocalHA -- "本地服务调用" --> HA
    BargeIn -- "client.interrupt \n 强制中断信号" --> WS
    WS -- "response.text.delta / response.final_text \n 下行最终文本" --> EdgeTTS
    
    LB <--> ConnMgr
    
    CloudASR -- "音频转文本" --> CloudAsrModel
    RoutePolicy -- "闲聊 / 复杂规划" --> Planner
    Planner -- "plan / tool choice / final text" --> AgentLoop
    AgentLoop -- "final text" --> AsyncQueue
    Omni -.-> |"可选实验链路：audio/text -> audio/text/tool"| AsyncQueue
    
    %% 打断与工具调用控制流
    AsyncQueue -.-> |"截断指令 (打断可选实时模型)"| Omni
    SkillRegistry <--> |"控制家庭设备"| HA
    SkillRegistry <--> |"MCP 工具"| MCP
    SkillRegistry <--> |"执行第三方服务"| API
    SkillRegistry -.-> |"Observation / Tool Result"| AgentLoop
```

## 数据流时序图

下面是 cascaded 主链路的运行时时序：端侧 ASR 高置信短命令走本地路由，低置信/长句走云端 ASR 兜底，再进入文本 Agent，最终 final text 回到端侧 Sherpa-ONNX TTS 播报，并包含播放中打断（Barge-in）分支。

```mermaid
sequenceDiagram
    autonumber
    participant Mic as 麦克风(16kHz)
    participant Wake as 唤醒/会话状态机
    participant VAD as VAD 端点检测
    participant EASR as 端侧 ASR<br/>(FasterWhisper)
    participant NLU as Fast NLU
    participant LR as 本地路由器<br/>(HA/MQTT/System)
    participant WS as Cloud Gateway<br/>(WebSocket)
    participant SESS as CognitiveSession
    participant CASR as Cloud ASR<br/>(GeminiCloudAsr)
    participant RP as RoutePolicy
    participant AGENT as Fast/LLM AgentLoop
    participant HA as Home Assistant / Skills
    participant ETTS as 端侧 TTS<br/>(Sherpa-ONNX)
    participant SPK as 扬声器

    Mic->>Wake: PCM 帧
    Wake->>VAD: 唤醒后进入 command/chitchat
    VAD->>EASR: utterance PCM (端点闭合)
    EASR-->>EASR: AsrResult(text, confidence, source)

    alt 高置信短命令 (conf ≥ 0.85)
        EASR->>NLU: text
        NLU->>LR: IntentRequest(domain/action)
        LR->>HA: 本地服务调用 (低延迟)
        HA-->>ETTS: 执行结果 final text
    else 低置信 / 空文本 / 长句
        EASR->>WS: input_audio_buffer.append + commit (原始PCM)
        WS->>SESS: 转发事件
        SESS->>CASR: transcribe(PCM)
        CASR-->>SESS: AsrResult(text)
        SESS->>RP: prepare_text_for_model(text)
        alt 明确家控
            RP->>AGENT: FastHomeControlLoop
            AGENT->>HA: search_entities → call_service
        else 复杂/多步/闲聊
            RP->>AGENT: LLMAgentLoop (GeminiPlanner)
            AGENT->>HA: plan→tool→observe→final
        end
        HA-->>AGENT: observation / tool_result
        AGENT-->>SESS: final text
        SESS->>WS: response.text.delta (direct text)
        WS->>ETTS: 下行 final text
    end

    ETTS->>SPK: 合成音频 → Jitter Buffer → 播放

    opt 播放中用户说话 (Barge-in)
        VAD->>SPK: 检测到 SPEAKING, 清空 Jitter Buffer
        VAD->>WS: client.interrupt
        WS->>SESS: interrupt()
        SESS-->>SESS: interrupt_event.set() + 清空 send_queue
    end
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
- `models`：云端认知后端适配层。当前支持 `MockStreamingBackend`、级联式骨架和 Gemini Live 可选实验后端；后续会拆出 `CloudAsrBackend` 与文本 Agent 后端。
- `home_assistant`：Home Assistant REST/WebSocket API 客户端和工具路由。

### `air_engine/edge`

端侧能力，面向家庭音箱、树莓派、N100 主机或其他本地设备：
- `audio`：VAD、Jitter Buffer、编解码、录音和播放。
- `wake`：唤醒词后的会话状态，区分睡眠、命令和闲聊模式。
- `asr`：端侧 ASR 适配层，当前提供 `MockAsr` 和 `FasterWhisperAsr`，后续可接入 Sherpa-ONNX、Paraformer 等。
- `nlu`：端侧快速意图分类和槽位抽取，用于明确家庭控制。
- `home_assistant`：端侧本地 Home Assistant 客户端，低延迟执行服务调用。
- `mqtt`：端侧 MQTT 客户端，用于本地局域网设备、DIY 控制器和非 Home Assistant 自动化。
- `system`：端侧系统动作客户端，只允许执行显式白名单里的固定命令，用于本地脚本、桌面自动化和设备命令。
- `router`：端侧本地意图路由，当前支持 Home Assistant、MQTT 和系统白名单动作，后续扩展更多控制域。
- `tts`：端侧 TTS 适配层，提供控制台 Mock 和 Sherpa-ONNX VITS 适配器。Sherpa-ONNX TTS 采用流式分句合成（`split_speech_chunks` 按句切分，首句先出声降低首字音延迟），并支持 `interrupt()` 在播报中途被打断（barge-in 时 `abort` 当前播放、清空后续分句）。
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

核心协议不直接绑定 Home Assistant 或 Wyoming。Home Assistant、Wyoming、MQTT、HTTP API、系统脚本和闲聊模型都应作为输入/输出或工具适配层接入；AIRE 自己的主路径保持“异步意图路由”抽象：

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

## 主链路模型策略

AIRE 主链路采用可解释、可调试的级联形态，不依赖单一 Omni 模型完成所有事情：

```text
Edge Wake / VAD
-> Edge ASR
-> ASR Route
   ├── 高置信短命令：Fast NLU / Local Router
   ├── 高置信复杂文本：Cloud Text Agent
   └── 低置信或长音频：Cloud ASR -> Cloud Text Agent
-> LLM Agent / Skills
-> final text
-> Edge TTS
```

这样拆分后，每一层职责更清晰：

- **Edge ASR**：网络差也可用，短命令低延迟落域，优先保护隐私。
- **Cloud ASR**：网络良好时处理长句、低置信、中英文混说和复杂表达。
- **Text LLM Agent**：只处理文本、规划、工具调用、追问和 final text。
- **Edge TTS**：严格播报 final text，不让语音模型二次改写工具执行结果。
- **Omni / Gemini Live**：保留为实验链路，用于验证实时多模态能力，不作为主路径依赖。

后端抽象按职责拆分：

```text
Edge ASR       faster-whisper / Sherpa-ONNX / Paraformer
Cloud ASR      Gemini STT / Whisper API / Paraformer / provider STT
Planner LLM    Gemini / OpenAI / Qwen / Ollama
Edge TTS       Sherpa-ONNX TTS
Optional Omni  Gemini Live / Realtime Voice
```

当前仍保留已有 `StreamingCognitiveBackend` 适配层用于兼容 mock、Gemini Live 和 cascaded 骨架；后续主线会把它拆成更明确的 `CloudAsrBackend`、`TextAgentBackend` 和 `EdgeTtsBackend`。

### 文本后端：闲聊 + 工具结果成稿

主链路下「文本回复」由独立的 `TextBackend`（`air_engine/cloud/text`）负责，而不是借用 Planner 或 Omni：

- `chat`：自由闲聊和一般问答，带多轮上下文（`SessionContext.history`），输出适合语音播报的口语短句。
- `finalize`：把 Fast/LLM Agent 产出的内部 prompt（工具执行结果、观察）成稿为一句面向用户的播报文本。

这解决了两个问题：闲聊不再依赖把工具规划器当聊天模型用；`AIR_DIRECT_TEXT_RESPONSE=1` 时端侧 TTS 不会把「请用一句中文告诉用户结果」这类 prompt 逐字念出来。

`AgentLoopResult.is_final_text` 标记 `text_for_model` 是终稿还是待成稿 prompt：闲聊和 Planner 直接 final 是终稿；FastHomeControlLoop 的工具结果和 max-steps 兜底是待成稿，会先过 `TextBackend.finalize`。`LLMAgentLoop` 对未调工具就 final 的处理取决于 planner 能力：chat_capable planner（GeminiPlanner）的直接回答就是闲聊终稿；非 chat_capable planner（MockPlanner）交还 chat 后端。

**闲聊流式下发**：chat 路径（含 chat_capable planner 的直接回答）按句边界流式发送 `response.text.delta`，端侧收到一句合成播报一句，首声不等整段回复生成完；barge-in 会中断尚未下发的句子。

```bash
export AIR_TEXT_BACKEND="gemini"          # 文本后端：mock / gemini / none
export GEMINI_TEXT_MODEL="gemini-3.1-flash-lite"
export GEMINI_TEXT_TEMPERATURE="0.6"
```

`none` 时退回旧行为（`handled=False` 交给 model backend，兼容 Gemini Live 实验链路）；`mock` 用于离线无 API key 的开发自检。

环境变量方向：

```bash
export AIR_CLOUD_BACKEND="cascaded"      # 主链路：Cloud ASR + Text Agent
export AIR_CLOUD_BACKEND="gemini_live"   # 可选实验：Omni 原生音频
export AIR_CLOUD_AUDIO_ASR="1"           # audio commit 先走 Cloud ASR，再进文本 Agent
export AIR_CLOUD_ASR_BACKEND="gemini"    # 云端 ASR 使用 Gemini audio understanding
export GEMINI_ASR_MODEL="gemini-2.5-flash"
export GEMINI_ASR_LANGUAGE="zh-CN"
export AIR_EDGE_TTS_BACKEND="sherpa-onnx"
```

LLM Agent 配置：

```bash
export GEMINI_API_KEY="<api-key>"
export AIR_SYSTEM_PROMPT="你是 AIRE 家庭助手。家庭控制必须优先使用工具。"
export AIR_CLOUD_TOOL_GATE="1"
export AIR_LLM_AGENT_ENABLED="1"
export AIR_PLANNER_BACKEND="gemini"
export GEMINI_PLANNER_MODEL="gemini-3.1-flash-lite"
export GEMINI_PLANNER_TEMPERATURE="0.4"   # planner 兼任闲聊成稿，略高于纯规划
export GEMINI_PLANNER_TIMEOUT="20"
```

可选 Gemini Live 实验链路配置：

```bash
export AIR_CLOUD_BACKEND="gemini_live"
export GEMINI_LIVE_MODEL="gemini-live-2.5-flash-preview-native-audio"
export GEMINI_LIVE_RESPONSE_MODALITY="AUDIO"
```

`AIR_CLOUD_TOOL_GATE` 默认开启。它当前启用的是第一版 **确定性 FastHomeControlLoop**，不是完整 LLM agent：云端收到明确家庭控制文本时，先用 Fast NLU 判断目标技能，再按 `search_entities -> call_service` 的步骤调用 Home Assistant 工具，最后生成 final text。主链路下 final text 应回到端侧 TTS 播报，而不是交给 Omni 重新生成语音内容。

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
-> Edge TTS 严格播报
```

因此 Omni 模型不承担主链路能力。Planner LLM 负责复杂规划；AIRE 的 Skill/Tool 层负责权限、参数校验、执行和审计；端侧 TTS 负责把已确定的 final text 播报出来。服务端会记录 `voice.output_text`，用于对齐日志、播报文本和后续调试。

## 云端路由与 Agent 策略

AIRE 云端按任务复杂度分流：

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
      ├── Text LLM Agent -> Edge TTS
      └── 适合：闲聊、解释、最终文本回复和端侧播报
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

当前 `GeminiPlanner` 使用 google-genai **原生 function calling**（`tools=` + `FunctionDeclaration`，工具名中的 `.` 会转成 `_` 并映射回来），不再要求模型手写 JSON action。Planner 请求会带上：

- `SessionContext.history` 多轮上下文（支持“把它也关掉”这类指代）；
- 已执行工具的 function call / function response 轮次（结果 JSON 超过 4000 字符会截断，防止 `get_states` 之类的大观察撑爆 prompt）；
- 统一的 system instruction（家控工具规则 + 口语闲聊风格）。

`GeminiPlanner` 是 **chat_capable** 的：模型不调用工具直接输出的文本就是给用户的闲聊/问答终稿，按句流式下发到端侧 TTS——闲聊只需一次 LLM 往返，不再是「planner 一次 + chat 一次」。`MockPlanner` 等非 chat_capable planner 保持旧行为：final 且未调工具时交还 chat 后端。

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

开发 PC 入口已暴露 `--wake-mode`：

```bash
--wake-mode manual       # 默认，启动后手动 arm 一次，适合开发测试
--wake-mode always       # 跳过唤醒，启动后直接进入会话窗口
--wake-mode disabled     # 不启用唤醒，除非外部逻辑唤醒
--wake-mode openwakeword # 使用 openWakeWord 模型文件
--wake-mode porcupine    # 使用 Porcupine AccessKey 和关键词
```

长时间对话通过 `--conversation-mode continuous` 开启。唤醒后会话会保持到 `--conversation-idle-seconds` 超时；云端回复文本/音频到达时会刷新会话活跃时间，避免模型播报过程中自动睡眠。

端侧音频循环由 `EdgeAudioLoop` 编排：

```text
PCM Frame -> WakeWordDetector -> WakeSession -> VadDetector -> UtteranceBuffer -> Edge ASR -> Fast NLU
```

---

## 端侧 ASR 策略

ASR 保持可插拔，提供三种适配器：`MockAsr`、`FasterWhisperAsr`、`SherpaOnnxAsr`（SenseVoice）。

**推荐使用 SenseVoice（Sherpa-ONNX）作为端侧主 ASR**：它是中文原生多语模型，**默认输出简体中文**（避免 Whisper 在 `zh` 下常吐繁体），中文准确率明显高于 `whisper-tiny`，CPU/int8 上更快，离线整句识别契合「录完一句再识别」的循环。`sherpa_onnx` 依赖已随端侧 TTS 一起安装。

```text
MockAsr -> FasterWhisperAsr(tiny/base int8) -> SherpaOnnxAsr(SenseVoice / Paraformer)
```

SenseVoice 模型下载与配置：

```bash
# 模型来自 k2-fsa/sherpa-onnx release（约 1GB，含 int8）
# 解压到 models/sherpa-onnx/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/
export SHERPA_ONNX_ASR_MODEL=".../model.int8.onnx"
export SHERPA_ONNX_ASR_TOKENS=".../tokens.txt"
export SHERPA_ONNX_ASR_LANGUAGE="auto"   # zh / en / yue / ja / ko / auto
export SHERPA_ONNX_ASR_USE_ITN="1"
export SHERPA_ONNX_ASR_PROVIDER="cpu"
export SHERPA_ONNX_ASR_NUM_THREADS="2"
```

PC 语音循环用 `--asr sherpa-onnx` 启用。

`whisper-tiny` 仍可用于无法部署 SenseVoice 的设备；其 `zh` 输出常为繁体，适配器已加简体 `initial_prompt` 偏置并把 `beam_size` 提到 5，但简体效果仍不如 SenseVoice。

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

端侧 ASR 不再只是返回字符串，而是返回 `AsrResult`：

```text
text / language / language_probability / confidence / duration_seconds / source
```

**端云 ASR 融合默认开启**（`asr_cloud_fallback_enabled=True`），`handle_utterance` 是一个三层决策：

```text
decision=cloud_audio   端侧转写不可信（空 / 置信度 < 阈值, 默认 0.6）
                       -> 上传原始 utterance PCM 到 Cloud ASR 重新识别
                       -> 不把可疑文字交给 NLU 或云端 LLM

decision=local         端侧转写可信 + Fast NLU 命中本地家控意图
                       -> 端侧本地执行（最低延迟、可离线）

decision=cloud_text    端侧转写可信但是闲聊 / 复杂任务
                       -> 直接把端侧文字交给云端 LLM（无需重新识别）
```

关键点是**「不可信就送音频、不送错字」**：这才是真正的端云融合——端侧 ASR 识别不准时，云端 ASR 重新听原始音频，而不是让云端 LLM 去理解一段已经识别错的文字。决策通过 `edge_asr.route` 日志可观测。SenseVoice 的置信度较粗（空=0.0、非空=0.9）；`faster-whisper` 的置信度来自 segment metadata 的启发式估计。

由于 SenseVoice 置信度是二值的，「不可信」的判定还叠加了**字数/时长合理性检查**（对 ≥2 秒的 utterance 生效）：正常中文语速约 3-5 字/秒，转写字数低于 1 字/秒（长音频只出两个字=漏听）或高于 12 字/秒（不可能说这么快=误识别/幻觉）都会触发云端重识别。同样的密度上限也用于云端 Gemini ASR 的输出（LLM 型转写对噪声可能编造流畅文本，超限即丢弃，见 `gemini_asr.hallucination_suspected` 日志）。

Fast NLU 侧还有两类**强制上云降级**：否定句（“不要打开灯”“别开灯”——关键词匹配会看到 打开+灯 而误开灯）和复合命令（“开灯和空调”——只会执行第一个设备）。这两类文本即使端侧转写可信，也交给云端 LLM 推理。

## 核心机制：全双工与自然打断 (Barge-in)

打断是实时流架构中体验最关键的一环：
1. **端侧判定**：设备正在播放（云端音频或端侧 TTS）时，VAD 检测到用户开始说话。
2. **端侧动作**：清空本地播放队列停止播放；云端音频路径额外发送控制帧 `{"type": "client.interrupt"}`，端侧 TTS 路径调用 `tts.interrupt()`（`abort` 当前分句、清空后续）。
3. **云端动作**：认知引擎收到中断信号，立刻切断/清空向端侧下发音频的 Async Queue，并向云端认知后端发送截断指令，对齐上下文记忆。

**去抖（debounce）**：barge-in 要求**连续 N 帧语音**（`barge_in_min_speech_frames`，默认 5 帧 ≈ 100ms）才触发，中途遇静音清零。这样单个咔哒声、环境噪声或 TTS 回声残响不会误打断。`pc_voice_loop.py` 用 `--barge-in-min-frames` 调整。

**关于 AEC（声学回声消除）**：开发机麦克风若没有 AEC，外放时麦克风会听到 TTS 自己的声音，可能误触发自打断。**Jabra Speak 410 等会议扬声器自带硬件 AEC，但只能消除「从它自己喇叭放出来」的声音**——必须让 TTS 播放也走 Jabra（`--output-device plughw:CARD=USB,DEV=0`），它的 AEC 才有参考信号、才能消除回声。如果播放走的是别的声卡（如系统 `default`），Jabra 的 AEC 无法工作。

---

## 端侧 VAD 策略

VAD（Voice Activity Detection，语音活动检测）采用端侧优先策略。硬件麦克风、阵列、AEC、降噪和增益控制负责提供更干净的 PCM 输入；是否有人说话、何时端点结束、是否触发播放打断，优先由端侧算法判断。

当前实现拆成两层：

- `VadDetector`：检测器接口，输入 PCM16 mono 音频帧和采样率，输出是否有人声。
- `VadStateMachine`：状态机，将检测结果转换为 `SILENCE`、`SPEAKING`、`MAYBE_END`。

已提供三个检测器：

- `EnergyVadDetector`：无依赖能量阈值实现，用于本地开发、单元测试和安静环境兜底。
- `WebRtcVadDetector`：WebRTC VAD 适配器；**注意它只是「有无语音频段能量」检测，键盘/风扇/电视/音乐都会被判为 speech**，aggressiveness 只调阈值不增辨别力，容易误触发。
- `SileroVadDetector`（**推荐**）：神经网络 VAD，经 `sherpa_onnx` 加载 `silero_vad.onnx`，区分人声/非人声远好于 WebRTC，是减少误触发的根本手段。实测静音 0/100 误判、人声 216/279 命中。`--vad silero` 启用，配 `SHERPA_ONNX_VAD_MODEL`。

```text
EnergyVadDetector -> WebRtcVadDetector -> SileroVadDetector（当前推荐）
```

**起音去抖（减少误触发）**：除了换 Silero，`audio_loop.py` 还加了两道闸（对所有 VAD 生效）：
- 起始门限 `min_speech_onset_frames`（默认 3 帧）：要连续若干帧语音才开始收音，并保留 pre-roll 不切起音；单个咔哒/瞬态不会起一段 utterance。
- 最短 utterance `min_utterance_ms`（默认 200ms）：收完后过短的捕获直接丢弃，不进 ASR。

端云分工保持明确：端侧负责低延迟 VAD、端点检测和 barge-in；云端只接收 `client.interrupt` 事件并停止模型输出。

## 端侧说话人验证（只响应主人）

家庭场景常有多人或旁人说话。当前没有麦克风阵列/波束成形（Jabra 出单路 mono），改用**声纹验证**：注册主人声音后，运行时对每段 utterance 在 ASR **之前**算声纹嵌入，与主人 profile 做 cosine 相似度比较，低于阈值就忽略（不 ASR、不路由、不上云）。

- `air_engine/edge/speaker/SpeakerVerifier`：基于 `sherpa_onnx` 说话人嵌入模型（512 维）。实测同人相似度 1.0、异人 0.02 / 0.36，阈值 0.5 区分清晰。

两种模式：

1. **首位说话人锁定（推荐，免注册）**：`--speaker-primary-lock`。不需要任何注册——每轮对话里**谁先开口谁就是主要人**，本轮只认他、忽略其他人/重叠语音；会话 idle 睡眠后清空（`speaker.primary_reset`），下轮重新锁定。适合「直接多人对话、只关注发起者」的场景。
2. **声纹注册（固定主人）**：`python pc_enroll_speaker.py` 录 5 段生成 profile，再 `--speaker-verify` 启用。只认这个注册过的人，跨会话持久。

被拒绝的 utterance 记 `speaker.rejected`。未配置 profile 且未开 primary-lock 时验证关闭（全部放行）。

```bash
export SHERPA_ONNX_VAD_MODEL=".../silero_vad.onnx"
export SHERPA_ONNX_SPEAKER_MODEL=".../speaker_eres2net_zh.onnx"
export SHERPA_ONNX_SPEAKER_PROFILE=".../owner_speaker.json"
export SHERPA_ONNX_SPEAKER_THRESHOLD="0.5"
```

**多人/重叠的预期行为**：旁人单独说话声纹不匹配→拒绝；多人重叠时混合声纹也难匹配主人→多半拒绝（宁可忽略混乱输入）。这是端侧单麦能做到的「多说话人处理」=只响应主人。波束成形、声源分离、说话人分离式 diarization 不在当前范围。声纹 profile 属个人数据，放在已 gitignore 的 `models/` 下。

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

连续对话模式适合调试“唤醒一次，连续追问”。**推荐的全链路配置**：SenseVoice 端侧 ASR + 端云融合 + 端侧 TTS + barge-in，并把播放也走 Jabra 以启用其硬件 AEC：

```bash
python pc_voice_loop.py \
  --input-device plughw:CARD=USB,DEV=0 \
  --output-device plughw:CARD=USB,DEV=0 \
  --wake-mode always \
  --conversation-mode continuous \
  --conversation-idle-seconds 60 \
  --asr sherpa-onnx \
  --vad silero \
  --edge-tts sherpa-onnx --edge-output-rate 48000 \
  --no-play-cloud-audio \
  --asr-cloud-fallback \
  --barge-in --barge-in-min-frames 5 \
  --speaker-primary-lock
```

（`--speaker-primary-lock` 免注册：每轮对话锁定首位说话人。若想固定只认某个人，改用 `--speaker-verify` 并先 `python pc_enroll_speaker.py` 注册。）

要点：`--output-device` 指向 Jabra（`plughw:CARD=USB,DEV=0`）让 TTS 经 Jabra 喇叭播出，板载 AEC 才能消除回声；`--edge-output-rate 48000` 把 TTS 音频重采样到 Jabra 的硬件原生采样率（见下方说明）；`--asr sherpa-onnx` 用 SenseVoice（简体、更准）；`--asr-cloud-fallback`（默认已开）在端侧不可信时上传音频让云端 ASR 重识别；`--barge-in-min-frames` 调整打断去抖灵敏度。如果还误打断，先用耳机排除回声，或调高 `--barge-in-min-frames` 和 `--webrtc-aggressiveness`。

**播放采样率坑（语速过快）**：部分 USB 扬声器（如 Jabra Speak 410）在 ALSA `hw_params` 里"接受" 16kHz，但硬件时钟其实是 48kHz，`plughw` 不会重采样，于是 16k 的 TTS 音频被按 48k 时钟播出 → **语速快 3 倍**。解决：把端侧 TTS 重采样到设备原生采样率，用 `--edge-output-rate 48000` 或 `.env` 的 `SHERPA_ONNX_TTS_OUTPUT_SAMPLE_RATE="48000"`。走系统 `default`（PipeWire 会自动重采样）则不需要。判断设备原生采样率：`aplay -D plughw:CARD=USB,DEV=0 <某采样率的wav>` 计时，播放时长与音频时长不符即采样率不对。

Sherpa-ONNX TTS 需要先配置模型文件。当前已下载并配置官方中文 VITS 模型 `sherpa-onnx-vits-zh-ll`，adapter 使用 `sherpa_onnx` Python API 直接加载模型：

```bash
export SHERPA_ONNX_TTS_VITS_MODEL="/media/luo/Game/data/code/AsynchronousIntentRoutingEngine/models/sherpa-onnx/sherpa-onnx-vits-zh-ll/model.onnx"
export SHERPA_ONNX_TTS_VITS_TOKENS="/media/luo/Game/data/code/AsynchronousIntentRoutingEngine/models/sherpa-onnx/sherpa-onnx-vits-zh-ll/tokens.txt"
export SHERPA_ONNX_TTS_VITS_LEXICON="/media/luo/Game/data/code/AsynchronousIntentRoutingEngine/models/sherpa-onnx/sherpa-onnx-vits-zh-ll/lexicon.txt"
export SHERPA_ONNX_TTS_RULE_FSTS="/media/luo/Game/data/code/AsynchronousIntentRoutingEngine/models/sherpa-onnx/sherpa-onnx-vits-zh-ll/phone.fst,/media/luo/Game/data/code/AsynchronousIntentRoutingEngine/models/sherpa-onnx/sherpa-onnx-vits-zh-ll/date.fst,/media/luo/Game/data/code/AsynchronousIntentRoutingEngine/models/sherpa-onnx/sherpa-onnx-vits-zh-ll/number.fst"
export SHERPA_ONNX_TTS_SID="0"
export SHERPA_ONNX_TTS_PROVIDER="cpu"
export SHERPA_ONNX_TTS_NUM_THREADS="2"
export SHERPA_ONNX_TTS_OUTPUT_SAMPLE_RATE="48000"  # 重采样到播放设备原生采样率（Jabra=48000）
```

如果要测试“手动唤醒一次后进入长对话窗口”，使用：

```bash
python pc_voice_loop.py \
  --input-device plughw:CARD=USB,DEV=0 \
  --output-device default \
  --wake-mode manual \
  --conversation-mode continuous \
  --conversation-idle-seconds 60 \
  --asr faster-whisper \
  --vad webrtc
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
[asr:meta] source=... language=... confidence=...
[asr:fallback] low-confidence edge ASR; sending original audio to cloud
[route] intent=... target=local|cloud|reject domain=... action=...
[cloud:text] 云端返回文本，随后由端侧 Sherpa-ONNX TTS 播报
[cloud:tool] ...
```

开启端云 ASR fallback：

```bash
python pc_voice_loop.py \
  --input-device plughw:CARD=USB,DEV=0 \
  --output-device default \
  --asr faster-whisper \
  --language zh \
  --vad webrtc \
  --asr-cloud-fallback \
  --asr-cloud-fallback-confidence 0.45
```

如果端侧 ASR 文本为空，或 `confidence < 0.45`，脚本会把当前 utterance 的原始 16kHz PCM 音频上传给云端处理。阈值可以按实际麦克风、噪声和模型大小调高或调低。

如果只想验证云端音频输入路径，可用 wav/pcm 文件直接测试：

```bash
python cloud_audio_test.py ./sample.wav --quiet-audio
```

服务端日志应出现：

```text
input_audio.commit ...
cloud_asr.result source=... language=... confidence=... text=...
voice.input_text route=...
```

可选 Gemini Live 实验链路仍保留。连接 Gemini Live 后端时，`pc_voice_loop.py` 可以打印云端文本/工具事件，并把 `response.audio.delta` 按 Gemini Live 的 24kHz PCM 输出到本机播放器。主链路测试建议关闭云端音频播放，使用端侧 Sherpa-ONNX TTS：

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

### 3. 运行测试

单元测试覆盖云端路由、文本后端 finalize/历史、闲聊解耦、降级兜底和端侧 TTS 分句/打断逻辑（不依赖网络和音频设备）：

```bash
/home/luo/pyvenv/base/bin/python -m pip install -r requirements-dev.txt
PYTHON=/home/luo/pyvenv/base/bin/python ./run_tests.sh
```

本机的 ROS 环境会污染 pytest 插件，`run_tests.sh` 会禁用插件自动加载并只显式启用 `pytest-asyncio`。

---

## 开发计划 (Roadmap)

本项目采用敏捷迭代的方式进行开发，分为以下几个关键阶段：

### 主链路重构计划：端云 ASR + 文本 Agent + 端侧 TTS

下一阶段优先把主路径从 Omni-first 调整为 cascaded-first：

1. **统一 ASR 路由输入**：完善 `AsrResult`，纳入文本、语言、置信度、音频时长、来源和网络状态；RoutePolicy 根据 metadata 决定端侧文本路由或云端音频重识别。
2. **抽象 Cloud ASR Backend**：新增 `CloudAsrBackend` 接口，第一版可接 Gemini/Whisper 云端 ASR，输入 utterance PCM，输出 `AsrResult`。
3. **调整云端会话流**：`input_audio_buffer.commit` 不再默认进入 Omni 回答，而是先走 Cloud ASR，再进入现有 `RoutePolicy -> FastHomeControlLoop / LLMAgentLoop`。
4. **接入 Sherpa-ONNX Edge TTS Backend**：端侧只使用 Sherpa-ONNX TTS；云端只返回 final text。
5. **修改 PC 语音循环**：支持 `final text -> edge tts -> output device`，保留 `--play-cloud-audio` 作为 Gemini Live 实验模式。
6. **保留 Omni 可选链路**：Gemini Live 继续用于对照测试实时语音、多模态和工具调用，但不再要求主链路依赖它。
7. **回归测试矩阵**：覆盖短家控、高置信端侧 ASR、低置信云端 ASR fallback、闲聊、多轮追问、打断和长时间对话。

### 迭代计划：延迟、打断与音色一致性（当前迭代）

按性价比排序的下一轮迭代，聚焦体验三要素：首声延迟、打断可靠性、声音品质。

1. [x] **TTS 重采样换 polyphase**：`_resample` 的 `np.interp` 线性插值在 16k→48k 上采样时产生镜像失真（听感发闷、沙哑）。改为 `soxr`（优先）→ `scipy.signal.resample_poly`（次选）→ 线性插值（兜底）。
2. [x] **TTS 播放后台化（修本地路径 barge-in）**：本地路由命中后 `speak_text` 在采音循环里同步 `await`，播报期间 VAD/打断/唤醒超时全部停摆。改为播放队列 + 后台 worker，采音循环只投递文本；barge-in 时清空队列并 abort 当前播放。
3. [x] **chat 流式下发**：闲聊改用 `generate_content_stream`，云端按句边界切分逐句下发 `response.text.delta`，端侧收到一句合成一句，砍掉「等整段 final text 才出第一声」的串行延迟。
4. [x] **Planner 升级为原生 function calling 并合并闲聊**：`GeminiPlanner` 弃用「prompt 里塞 JSON schema」，改用 google-genai 原生 `tools=`；传入 `SessionContext.history`（修多轮指代）；加超时、缓存 client、observations 摘要截断。planner 不调工具直接产出的文本就是闲聊终稿（且按句流式下发），消灭「planner 一次 + chat 一次」的双 LLM 往返。
5. [x] **ASR 融合信号重做**：SenseVoice 置信度是二值（空=0.0 / 非空=0.9），「低置信走云端」实际退化为「空文本走云端」。补充字数/时长比合理性检查；Fast NLU 对否定句（"不要开灯"）和复合命令（"开灯和空调"）降级上云；Gemini 云端 ASR 输出做时长-文本 sanity check 防幻觉。
6. [ ] **端云音色一致性**：坚持「云端只出文本、所有出声走端侧 TTS」的单一音源架构，音色一致性由架构保证。音质问题通过升级端侧模型解决（评估 kokoro-multi-lang / matcha-icefall-zh），不引入云端 TTS 补音质。若未来端侧算力不足必须引入云端 TTS，按此优先级对齐：同一模型两端部署（端侧 int8/CPU、云端 fp16/GPU，同权重同音色）> 云端 zero-shot 克隆端侧音色（CosyVoice 类，以端侧合成样本为 reference）> 蒸馏对齐（云端好嗓子批量合成语料微调端侧模型）。无论哪条路都要做响度归一化（约 -16 LUFS）、语速对齐和统一输出采样率，且混用时分工必须固定可预期（端侧=即时确认、云端=长内容），不允许随机切换音源。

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
- [x] 增加 SenseVoice（Sherpa-ONNX）端侧 ASR 适配器作为主 ASR：简体中文原生、更准更快。
- [x] 端云 ASR 融合默认开启：端侧不可信时上传音频让云端 ASR 重识别，而非把错字交给 LLM。
- [x] barge-in 去抖（连续 N 帧语音才打断）+ Jabra 硬件 AEC 接线说明，减少误打断。
- [x] 增加 SileroVadDetector（神经网络 VAD）+ utterance 起音去抖/最短丢弃，显著减少非人声误触发。
- [x] 增加端侧说话人验证（声纹）+ 注册脚本：只响应主人声音，缓解多人/旁人干扰。
- [x] 增加免注册「首位说话人锁定」模式：每轮对话锁定发起者，忽略他人，会话结束重置。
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
- [x] 端侧 Sherpa-ONNX TTS 流式分句合成 + 可打断（barge-in 中途 abort 播放、清空后续分句）。
- [ ] 建立 Home Assistant area/entity 映射，替换当前简化槽位映射。

### Phase 3: 认知流与大模型集成 (Cognitive Engine & Cloud Backends)
- [x] 拆分模型适配层和认知会话层。
- [x] 将云端模型层抽象为 `StreamingCognitiveBackend`，支持 mock、Gemini Live 和 ASR+LLM+TTS 两种真实形态。
- [x] 增加 Gemini Live API 后端骨架，作为可选多模态实时实验链路。
- [x] 增加 `CascadedVoiceBackend` 骨架，作为主链路重构基础。
- [x] 联调 Gemini Live API 的真实文本输入与音频输出。
- [x] 抽象 `CloudAsrBackend`，将云端音频输入先转成 `AsrResult`，再进入文本 RoutePolicy / AgentLoop。
- [x] 将 `input_audio_buffer.commit` 主路径改为 `Cloud ASR -> Text Agent`，而非默认 Omni 直接回答。
- [x] 接入 Sherpa-ONNX TTS adapter，支持 final text 本地播报。
- [x] 修改 PC 语音循环，支持云端只返回 final text、端侧 TTS 播放；保留 Gemini Live 音频播放为实验参数。
- [ ] 完成端云 ASR 协调回归：短命令端侧识别、低置信音频云端识别、长句闲聊、多轮追问。
- [ ] 联调 Gemini Live API 的真实音频输入、转写和工具调用，作为可选 Omni 对照链路。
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
- [x] 接入真实文本后端 `TextBackend`（`chat` 闲聊 + `finalize` 工具结果成稿），支持 Gemini/Mock，并加入 `SessionContext.history` 多轮上下文。
- [x] 将闲聊从 Planner 解耦：Planner 未调用工具就 final 时交还 chat 后端，避免用工具规划器当聊天模型。
- [x] 后端错误处理与优雅降级：Cloud ASR / Planner / Text 后端失败或超时时播报兜底话术，不再沉默或抛栈、不念内部 prompt。
- [x] 增加 pytest 回归测试（路由、finalize、history、闲聊解耦、降级、端侧 TTS 分句/打断），见 `tests/` 与 `run_tests.sh`。
- [ ] 增加 Weather Skill，先接入 Open-Meteo，实现 `weather.get_current` 和 `weather.get_forecast`。
- [ ] 将 Gemini Live function declarations 改为从 `SkillRegistry` 动态生成，使 Omni 直连工具和 LLM Agent 共用同一套 ToolSpec。
- [ ] 将 LLM Tool Call 进一步归一化为 `IntentRequest`，支持更严格的权限、追问和多步任务策略。
- [ ] 增加 MCP adapter，将 MCP server tools 暴露为 AIRE ToolSpec。
- [ ] 完善真实的上下文截断（Truncation）逻辑，对齐大模型记忆与实际播放进度。

### Phase 4: 生产环境部署 (Production Readiness)
- [ ] 引入 Redis 维护跨节点的 Session 状态和连接管理。
- [ ] 增加身份鉴权机制。
- [ ] 支持 Opus 等高效音频编解码压缩，优化带宽占用。
- [ ] 压力测试与负载均衡 (Nginx/HAProxy) 配置。
