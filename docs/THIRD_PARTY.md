# 第三方资料与依赖

2026-11-25 按实际安装版本、官方文档与固定源码交叉核对。依赖版本见 `backend/requirements.txt` 和 `frontend/package-lock.json`。

| 范围 | 依据与使用方式 |
| --- | --- |
| 个人联网二维码 | 本地使用 [qrcode-terminal 0.12.0](https://github.com/gtanner/qrcode-terminal) 的 vendor/QRCode，Kazuhiko Arase 的 MIT 实现。转换为 ES 模块并去除 Flash 绘制，见[许可与改动](../frontend/public/QRCode-LICENSE.txt)。 |
| SIWC | [概览](https://developers.openai.com/siwc/token-sharing-open-source)、[注册及权限](https://developers.openai.com/siwc/token-sharing-open-source/sign-in)、[账号与凭据](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions)、[预览限制](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations)。用于本地动态注册及订阅推理。 |
| SDK | [SDK 指南](https://learn.chatgpt.com/docs/codex-sdk)、[App Server](https://learn.chatgpt.com/docs/app-server)、[0.172.0 Python API Reference](https://github.com/openai/codex/blob/rust-v0.172.0/sdk/python/docs/api-reference.md)、[同版 Getting Started](https://github.com/openai/codex/blob/rust-v0.172.0/sdk/python/docs/getting-started.md)。探针使用锁定 SDK 与配套 CLI。 |
| Python 协议 | [Pydantic discriminated union](https://docs.pydantic.dev/latest/concepts/unions/)、[FastAPI response models](https://fastapi.tiangolo.com/tutorial/response-model/)。消息的权威契约在 Python。 |
| 浏览器库 | [React](https://react.dev/reference/react-dom/client/createRoot)、[react-markdown](https://github.com/remarkjs/react-markdown)、[KaTeX](https://katex.org/docs/options.html)、[ECharts](https://echarts.apache.org/handbook/en/how-to/chart-types/line/basic-line/)。正式库调用，本地打包字体与脚本。 |
| DeepTutor | 阅读提交 [1284116 的 README](https://github.com/HKUDS/DeepTutor/blob/1284116f92368480aef3a47f91b8df9e9b105062/README.md) 及 [LICENSE](https://github.com/HKUDS/DeepTutor/blob/1284116f92368480aef3a47f91b8df9e9b105062/LICENSE)。仅参考学习工作区与提供方状态的职责，未复制代码、视觉资产或数据。该提交标注 Apache-2.0。 |
| Phase 1 原件校验 | [pypdf](https://github.com/py-pdf/pypdf) 检查 PDF 结构，[Pillow](https://github.com/python-pillow/Pillow) 检查图像，[olefile](https://github.com/decalage2/olefile) 检查旧版 Office 容器，[python-multipart](https://github.com/Kludex/python-multipart) 处理分块上传。 |
| Phase 1 表格与 PDF 阅读 | [python-calamine](https://github.com/dimastbk/python-calamine) 在本机只读工作簿数据，Windows/Python 3.12 实测 wheel。 [PDF.js](https://mozilla.github.io/pdf.js/examples/) 渲染 PDF。CMap 与标准字体的随附许可证随构建复制。 |
| Office 转换 | [LibreOffice 格式表](https://help.libreoffice.org/latest/en-US/text/shared/guide/convertfilters.html) 与 [启动参数](https://help.libreoffice.org/latest/en-US/text/shared/guide/start_parameters.html)。使用用户本机安装的程序和独立转换配置。 |
| Phase 2 本地图文索引与 OCR | [pypdfium2](https://github.com/pypdfium2-team/pypdfium2)（锁定 `pypdfium2==5.15.2`，Apache-2.0 / BSD-3-Clause）在受控子进程中对无文字层 PDF 页面做限额光栅化；[Windows.Media.Ocr](https://learn.microsoft.com/en-us/uwp/api/windows.media.ocr.ocrengine) 通过本机 Windows 10/11 PowerShell WinRT 进程执行离线中文/英文 OCR（需本机安装 `zh-Hans-CN` 或 `en-US` 等 Windows OCR 语言包，无外部模型权重下载或网络请求；非 Windows 或缺少语言包时自动降级）。OOXML `.pptx`/`.docx` 使用 Python 标准库 `zipfile` 与 `xml.etree.ElementTree` 受限解析，不跟随外部关系。 |
| 工作台字体 | [Google Sans (`googlefonts/googlesans`)](https://github.com/googlefonts/googlesans/releases) v14.000（以 `opsz=17`、`GRAD=0` 实例化可变字重 `400..700` 并裁剪拉丁/数字/半角标点 WOFF2 子集）与 [Noto Sans SC (`google/fonts` `ofl/notosanssc`)](https://github.com/google/fonts/tree/main/ofl/notosanssc)（中文及全角标点 `wght 400..700` 本地 `unicode-range` WOFF2 子集）。两套字体均按 SIL Open Font License 1.1 授权，随应用在 `frontend/public/fonts/` 提供对应 `OFL.txt` 原文，加载不依赖外网。 |

本轮尝试通过 Mobbin 检索图表页面，连接器返回 INVALID_ARGUMENT，未取得可核查的案例。样例设计依据用户选择和实际浏览器渲染。发布时仍需针对最终打包内容核查第三方许可及声明。
