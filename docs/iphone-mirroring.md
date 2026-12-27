# iPhone 镜像连接

在 Mac 上通过系统自带的「iPhone 镜像」运行 Mash，不需要 ADB、模拟器或越狱。

> 自动化可能违反游戏服务条款，存在封号风险，请自行判断。

## 使用

1. 打开「iPhone 镜像」并连接手机，启动 FGO，让画面处于横屏。在「显示」菜单中选择「放大」，画面越大，数字识别越准。
2. 打开 Mash，点右下角连接状态，把连接方式切到「iPhone 镜像」。
3. 点「检查画面」。首次使用时系统会请求「屏幕录制」权限，允许后重新启动 Mash。再到系统设置 → 隐私与安全性 → System & App Protection Override 中添加 Mash，允许它控制整台 Mac。只勾选 iPhone Mirroring 不够，实测系统会丢弃模拟的鼠标点击。macOS 27.3 之前改在「辅助功能」中允许 Mash。
4. 缩略图显示游戏画面后，按原有方式配置队伍并开始任务。

运行期间请注意：

- 点击会占用鼠标，并把 iPhone 镜像切到前台。运行时不要用这台 Mac 做别的事。
- 战斗任务运行期间，镜像窗口旁会显示置顶的控制条，可以暂停、继续或停止，并显示已完成的轮数。也可以按 `⌃⌥P`（Control + Option + P）或点 Mash 里的「暂停任务」。当前操作完成后才会暂停，暂停后鼠标可以正常使用，切到其他程序时控制条会隐藏，切回 iPhone 镜像或 Mash 时再出现。其他任务不支持暂停，也不显示控制条。
- 镜像窗口可以被普通窗口盖住：截图不受影响，每次点击前 Mash 会自动把它切到最前。
- 镜像窗口不能最小化或放到其他桌面。如果落点被「始终置顶」的窗口（如画中画、悬浮工具）盖住，Mash 取消该次点击并报错，不会点到其他窗口。
- 拿起并解锁手机会断开镜像，战斗任务随之自动暂停并保留进度。重新连接、回到 FGO 横屏后，点控制条上的「继续」。Mash 不会代替你点 Connect 或自动继续。断开时正在进行的操作会在继续后接着做，如果期间改动过游戏画面，进度可能对不上。其他任务会报错停止。
- 抓包和分辨率设置不可用。

## 宽屏校准

识别逻辑按 16:9 设计。iPhone 更宽，FGO 把弹窗放在正中，把 HUD 按钮移到安全区以内：左右避开灵动岛，底部按钮再上移约 30～45 像素（以高 1080 计），避开屏幕底部的横条。Mash 按界面选择布局，把画面重新拼成 1920×1080 再识别，点击时反向换算。

现有数值在日服、874×402 点的 iPhone（左右安全区各 62 点）上实测：

| 界面 | 状态 |
| --- | --- |
| 主界面、助战选择、编队确认 | 已测量，界面和按钮能正确识别 |
| 战斗、御主技能、技能目标弹窗 | 已测量，波次识别正确 |
| 选卡 | 已测量，三回合的卡色、暴击率、助战标记和宝具状态识别正确 |
| 牵绊、经验、掉落、连续出击 | 弹窗居中，识别正确 |
| AP 恢复 | 弹窗居中，已实测自动使用黄金果实 |
| 换人、令咒、助战列表刷新、好友申请 | 按居中弹窗处理，未实测 |

其他机型的安全区不同，需要重新测量。

以下命令使用装有 [cv-runtime 依赖](../CONTRIBUTING.md#开发环境)的 Python，终端也需要「屏幕录制」权限。先切到要检查的界面，再在仓库根目录采集原始画面：

```bash
cd sidecar/cv-code && python -m mash_cv.tools.mirror capture --helper ../../src-tauri/resources/iphone-mirroring/mash-mirror-helper --out ../../.screenshots/iphone --count 1
```

分析截图。输出包含选中的布局、每个控件的匹配分数和水平偏移 `dx`，并保存拼好的 16:9 画面供目视检查：

```bash
cd sidecar/cv-code && python -m mash_cv.tools.mirror analyze ../../.screenshots/iphone/*.png --servers ../../src-tauri/resources/servers --server jp --out ../../.screenshots/iphone-mapped
```

`dx` 接近 `-edge` 表示控件贴左，接近 0 表示居中，接近 `edge` 表示贴右。`analyze` 只测水平偏移，纵向偏移需对照保存的画面判断。布局用 `dx` 和 `dy` 微调各区域。据此修改 [layouts.json](../sidecar/cv-code/mash_cv/assets/iphone_mirroring/layouts.json)。也可以把改好的副本命名为 `iphone_mirroring_layouts.json`，放到账号数据目录，重新连接后生效，无需重新构建。

窗口边框和标题栏会自动裁掉。仍有残留时，用 `insets` 按窗口宽高的比例裁掉四边。

更换机型后，依次检查：助战选择、编队确认、战斗主界面、技能目标弹窗、换人弹窗、御主技能展开、选卡、宝具卡、战斗结果各页、AP 恢复。

## 代码边界

- [镜像助手](../src-tauri/macos/mirror-helper/main.swift)用 ScreenCaptureKit 采集窗口，用鼠标事件执行手势。点击前确认目标窗口在前台且落点未被遮挡，结束后恢复光标位置。由 [build.rs](../src-tauri/build.rs) 编译，需要 Xcode Command Line Tools。
- [采集流](../sidecar/cv-code/mash_cv/streaming/mirror.py)启动助手并收发数据。画面静止时助手只发心跳，采集流据此重新发布同一帧。5 秒没有心跳视为断开。
- [布局映射](../sidecar/cv-code/mash_cv/streaming/mirror_layout.py)负责缩放、拼接和坐标换算。[界面判断](../sidecar/cv-code/mash_cv/detection/mirror_scene.py)复用 `cv.json` 的模板。选卡界面仍显示 BATTLE 标签，因此 `attack` 的优先级必须高于 `battle`。
- [Rust 会话](../src-tauri/src/device/iphone_mirroring.rs)实现 `ConnectedDevice`。执行器看到的始终是 1920×1080 的设备。

## 构建

```bash
pnpm tauri build --config src-tauri/tauri.iphone.conf.json
```

该配置使用独立的应用名和标识符，并关闭指向上游的自动更新。应用使用临时签名，重新构建后系统可能要求重新授予权限。在系统设置中移除旧条目后再次添加即可。
