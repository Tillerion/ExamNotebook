# ExamNotebook Android 1.0.0（10000）

## 连接电脑

首次连接或切换地址时，可点“扫码填入电脑地址”拍摄电脑显示的二维码，或从相册选择本地图片。只在手机上识别图片，拍摄文件使用应用私有缓存并在返回后删除。请核对主机名，再点“连接”。扫码始终只接受 HTTPS。无法识别时可重新拍摄或手动输入。二维码识别使用 ZXing Core 3.5.3（Apache-2.0，见 APK 内 assets/ZXing-LICENSE.txt）。

在电脑“设置 → 工作区与账号”开启个人联网，复制手机网址。在手机或平板连上同一专网，首次启动时粘贴该网址。Release 只接受 HTTPS 主机和可选端口，根目录末尾的斜杠会自动去掉。只连接自己信任的电脑。地址保存在本应用私有设置，APK 不内置个人地址。证书校验失败时请检查地址、电脑证书和设备时钟。

在“设置 → 工作区与账号”点“切换电脑地址”。登录页、错误页、断网或旧版网页仍可从原生顶部入口切换。导出完成或取消后再切换。**请先保存草稿、同步评分和笔记修改。** 确认切换后，原登录和本应用的离线内容会被清除。断网、重试或输入同一地址不会触发清理。若切换中断，下一次启动会先继续清理，成功后才连接新地址。

页面导出 PNG、SVG、PDF 和单文件 Markdown 时，在系统保存窗口选择位置。单文件最多 16 MiB。含图片的对话附件 ZIP、XMind 和任意外部下载不在此范围。保存完成以系统文件和原生提示为准。网页跟随网关更新，电脑端需配套包含本轮导出按钮标记的网页。

## 本地构建

使用 JDK 21、Gradle 8.13、Android SDK 36、Build Tools 36.0.0 和 AGP 8.13.2。在本目录运行。离线构建需要预先备齐对应依赖，完整 Release 检查包含 Android Lint。

```powershell
gradle --offline testDebugUnitTest testReleaseUnitTest assembleDebug
gradle --offline assembleRelease
```

Release 包名为 `dev.examnotebook.web`，最低 Android 8。提供完整的四个环境变量 `EXAM_ANDROID_KEYSTORE`、`EXAM_ANDROID_STORE_PASSWORD`、`EXAM_ANDROID_KEY_ALIAS`、`EXAM_ANDROID_KEY_PASSWORD`，或本目录私有 UTF-8 文件 `keystore.properties`，对应键依次为 `storeFile`、`storePassword`、`keyAlias`、`keyPassword`。指定任何一个环境变量后就只使用环境变量。请妥善保管签名材料，不要提交密钥、配置或测试 APK。开发证书和一次性签名包均不可正式分发。正式签名与旧体验包证书不同，无法直接覆盖安装，请先同步数据。

## 隔离验证

Debug 包名为 `dev.examnotebook.web.local`，允许在输入框填写带端口的 127.0.0.1 HTTP 源供隔离测试。调试网络规则只放开该回环地址。不要将个人地址、账号或证书写入构建参数。

- 若已有 Robolectric 4.16.1、AndroidX 及 API 35 的 android-all-instrumented 本地缓存，将环境变量 `ANDROID_TEST_JARS` 指向含 `android-all-instrumented-15-robolectric-13954326-i7.jar` 的目录，运行 `gradle --offline '-Pandroid.useAndroidX=true' "-PandroidTestJars=$env:ANDROID_TEST_JARS" testDebugUnitTest`。此选项启用 src/nativeTest 下的模拟测试，不会启动设备。
- 导出消息通道的浏览器测试见 `frontend/tests/mobile-export.spec.ts`。原生生命周期、冷启动清理和系统选择器模拟见 `NativeUiTest`。实际发布前仍需在隔离设备核对系统 WebView 版本、切址后旧站点数据、证书错误、离线阅读、文件选择器与旋转。
- 状态栏可用 `python check_status_bar.py 136 phone.png` 检查，将 136 换成设备状态栏实际像素高度，传入未缩放原图，需 Pillow。仍需查看截图确认图标、键盘和安全区。
