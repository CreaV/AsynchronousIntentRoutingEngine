# Asynchronous Intent Routing Engine

面向家庭环境的异步意图路由引擎。系统采用“端侧快速落域 + 云端复杂认知兜底”的混合架构：端侧负责唤醒、ASR、轻量 NLU、Home Assistant 本地控制、播放和打断；云端负责复杂对话、多轮推理、模型适配和跨服务工具调用。

## 新架构目标

1. **迁移到家庭环境**：以 Home Assistant 作为家庭设备、实体状态和服务调用的统一控制面。
2. **端侧优先响应**：灯光、空调、窗帘等明确家庭控制命令在端侧完成 ASR/NLU 后直接调用 Home Assistant，避免每次都上云。
3. **云端与端侧分层**：云端处理复杂模型、上下文、工具调用和会话；端侧处理音频 IO、唤醒、ASR、VAD、Jitter Buffer、播放中断。
4. **协议和实现解耦**：公共协议和意图结果放在 `common`，云端和端侧通过事件协议交互。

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
        ToolRouter[Function Call 路由 <br/> Home Assistant / 外部服务]
        
        ConnMgr <--> AsyncQueue
        AsyncQueue --> Context
    end
    class ConnMgr,AsyncQueue,Context,ToolRouter engine

    subgraph "4. Omni Model Foundation (大模型基座)"
        Omni((原生多模态流式 API <br/> e.g., Qwen-Omni))
    end
    class Omni model

    HA((Home Assistant <br/> 状态查询 / 服务调用))
    API((外部系统 API <br/> 天气、百科、日程))
    class API external
    class HA external

    %% 跨层数据流转
    Encoder -- "input_audio_buffer.append / input_text_buffer.commit" --> WS
    LocalHA -- "本地服务调用" --> HA
    BargeIn -- "client.interrupt \n 强制中断信号" --> WS
    WS -- "response.audio.delta \n 下行音频流" --> Jitter
    WS -- "response.text.delta \n 下行字幕流" --> Speaker
    
    LB <--> ConnMgr
    
    Context -- "合并音频与家庭状态" --> Omni
    Omni -- "流式返回 Audio / Text / Tool" --> AsyncQueue
    
    %% 打断与工具调用控制流
    AsyncQueue -.-> |"截断指令 (打断模型)"| Omni
    Omni -.-> |"Tool Call 请求"| ToolRouter
    ToolRouter <--> |"控制家庭设备"| HA
    ToolRouter <--> |"执行第三方服务"| API
    ToolRouter -.-> |"回调执行结果"| Omni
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
- `models`：模型适配层。当前保留 `MockOmniModel`，后续接入 Qwen-Omni-Realtime、OpenAI Realtime 或其他多模态模型。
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
端侧 ASR 文本或音频 -> Cloud Gateway -> Cognitive Engine -> Omni Model -> Tool Router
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
3. **云端动作**：认知引擎收到中断信号，立刻切断/清空向端侧下发音频的 Async Queue，并向 Omni 模型发送截断指令，对齐上下文记忆。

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
ALSA Mic -> WakeSession -> WebRTC VAD -> UtteranceBuffer -> ASR -> Fast NLU -> Local Router / Cloud Fallback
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
  --no-cloud-fallback \
  --max-utterances 1
```

---

## Home Assistant 接入方式

云端通过环境变量读取 Home Assistant 配置：

```bash
export HOME_ASSISTANT_URL="http://homeassistant.local:8123"
export HOME_ASSISTANT_TOKEN="<long-lived-access-token>"
```

当前预留了两个工具入口：
- `home_assistant.get_states`：获取 Home Assistant 全量实体状态。
- `home_assistant.call_service`：调用 Home Assistant 服务，例如 `light.turn_on`、`climate.set_temperature`。

后续模型 Function Calling 只需要输出上述工具名和参数，`HomeAssistantToolRouter` 会负责转发到 Home Assistant。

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
    │   ├── engine
    │   │   ├── connection_manager.py
    │   │   └── session.py
    │   ├── home_assistant
    │   │   ├── client.py
    │   │   └── tools.py
    │   └── models
    │       └── mock_omni.py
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
- [ ] 安装并联调真实端侧 ASR（第一版 `faster-whisper` tiny/base int8，后续 Sherpa-ONNX）。
- [x] 实现开发 PC 麦克风录音与本地播放器测试入口（ALSA `arecord`/`aplay`）。
- [ ] 实现生产端侧麦克风录音与本地播放器适配（`sounddevice`/`pyaudio` 或设备原生 SDK）。
- [x] 实现 Jitter Buffer 缓冲池基础结构。
- [x] 完成端侧打断基础路径（检测到说话即刻清空 Jitter Buffer 并上报中断信号）。
- [ ] 建立 Home Assistant area/entity 映射，替换当前简化槽位映射。

### Phase 3: 认知流与大模型集成 (Cognitive Engine & Omni Model)
- [x] 拆分模型适配层和认知会话层。
- [ ] 接入真实的流式多模态大模型 API (如 Qwen-Omni-Realtime)。
- [ ] 实现动态上下文组装机制（家庭状态、System Prompt、用户画像注入）。
- [ ] 实现大模型的 Function Calling 解析器。
- [x] 增加 Home Assistant Tool Router 基础结构。
- [ ] 开发 Agent Tool 路由，将云端 LLM Tool Call 归一化为 `IntentRequest`，支持 Home Assistant、MQTT、外部 API、系统控制和闲聊任务。
- [ ] 完善真实的上下文截断（Truncation）逻辑，对齐大模型记忆与实际播放进度。

### Phase 4: 生产环境部署 (Production Readiness)
- [ ] 引入 Redis 维护跨节点的 Session 状态和连接管理。
- [ ] 增加身份鉴权机制。
- [ ] 支持 Opus 等高效音频编解码压缩，优化带宽占用。
- [ ] 压力测试与负载均衡 (Nginx/HAProxy) 配置。
