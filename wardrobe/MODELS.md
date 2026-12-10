# 接入语言模型与视觉模型

两个模型可以分别配置，也可以指向同一套支持文本和视觉的服务。默认不配置、不下载模型、不调用模型；原有本机规则和颜色识别继续可用。

## 1. 准备一个能访问的模型

使用支持 OpenAI 兼容 `POST /v1/chat/completions` 的本机或局域网服务，例如 [Ollama 兼容接口](https://docs.ollama.com/api/openai-compatibility) 或 [llama.cpp Server](https://github.com/ggml-org/llama.cpp/tree/master/tools/server)。填写服务所暴露的**模型名或 alias**，不是产品名称。视觉模型还必须支持 Chat Completions 的 `image_url` 消息，且接受 JPEG data URL。普通文本模型不能识图。

- 应用所在电脑上的模型，地址用 `127.0.0.1`。
- 模型在另一台机器，例如 R2，地址填写**从运行衣橱的电脑可达**的私网 IPv4 和实际端口。模型如果只监听 R2 自己的回环地址，衣橱不能直接访问；优先同机运行或使用已经获准的本地转发，不要为衣橱绕开现有网络限制。
- 当前只接受回环或 RFC1918 私网地址；不接受公网地址、任意域名、查询串或 URL 中的用户名/密码。兼容服务需要密钥时用进程环境变量 `WARDROBE_TEXT_API_KEY` / `WARDROBE_VISION_API_KEY`，不要写进仓库、网页或聊天。当前未验证或启用任何付费服务。

## 2. 从衣橱目录启动

Windows PowerShell 示例，下面两个模型名都是示意，请改成已有的模型：

```powershell
$env:WARDROBE_TEXT_URL = "http://127.0.0.1:11434/v1/chat/completions"
$env:WARDROBE_TEXT_MODEL = "你的语言模型名"
$env:WARDROBE_VISION_URL = "http://127.0.0.1:11434/v1/chat/completions"
$env:WARDROBE_VISION_MODEL = "你的视觉模型名"
py -3 start.py --lan
```

macOS/Linux 示例，仅启用语言模型：

```sh
export WARDROBE_TEXT_URL=http://127.0.0.1:11434/v1/chat/completions
export WARDROBE_TEXT_MODEL='你的语言模型名'
python3 start.py --lan
```

如果只想用一种模型，删掉另一种对应的两个变量。服务明确支持 JSON 模式时，可以分别设 `WARDROBE_TEXT_JSON_MODE=1` 或 `WARDROBE_VISION_JSON_MODE=1`；不支持时保持默认，程序仍校验返回的结构。改完配置要重启衣橱服务。终端会显示 `configured` 或 `off`；页面「你的偏好 → 穿搭模型」也显示是否已配置。已配置不是在线探活；第一次实测可说「我想要看着利落，别像刚开完会」，观察「语言模型理解 · 本机核对搭配」。模型超时或返回无效结果时，界面会标记已切回本机规则。

## 3. 数据与执行边界

- 点击发送一句穿搭要求时，如果使用语言模型，只发送这句话、上轮的穿搭意图，以及当前这套的少量单品标签。不发送整柜数据、照片、衣橱日记或精确位置。可在该浏览器里关闭模型。
- 勾选「拍完自动填标签」只授权处理随后选中的一张照片，也可以在拍完后点「识图并填标签」处理当前这一张。结果直接填入未修改的名称、颜色、品类、风格和厚薄，不覆盖手动修改，不会替你保存。厚薄是估计，需核对；购买日期和材质不从普通单品照片编造。未配置或识别失败时，本机主色仍可用。
- 模型只能提出如何搭配、换哪个类别或需要澄清的建议。程序从已有且可穿的单品里选，锁住明确不换的部分。模型若猜了一个你没提到的换件类别，程序不照做。模型不能直接保存、撤回、删除、发消息、下单，也不会把模型输出当成代码或 HTML 执行。
- 不把模型请求或照片写进这个应用服务器的日志或磁盘。其他模型服务或转发服务各自的日志策略不受本应用控制；选可信的本机或私网服务。手机使用时也只在可信局域网开放，不要做公网端口映射。

## 本地验证

```sh
python -m unittest discover -s tests -p 'test_model*.py'
node --test tests/*.test.cjs
```

本仓库的接口回归使用合成提示与合成图片，不包含个人照片、用户凭据、真实服务配置或内网地址。想自行复跑手机浏览器到代理再到合成模型的完整链路，可先运行 `python tests/model_fixture.py`，分别把两个模型地址指向 `http://127.0.0.1:8921/v1/chat/completions`，模型名设为 `synthetic-text` 和 `synthetic-vision`，启动衣橱后用 Playwright 运行 `node tests/mobile-models.cjs`。

实测说明：隔离本机的 Qwen2.5-0.5B-Instruct 配合 llama.cpp 能返回有效的换鞋结果，但部分自然表达会给错类别或不合格结构；建议选指令遵循更好的模型，不把接口兼容当成理解准确。视觉链路用 JPEG 合成图片验证，真实识别质量取决于所接模型。
