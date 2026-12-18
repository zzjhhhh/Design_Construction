# 全自动智能装配平台 · 上位机

天津科技大学《设计与建造》第三学期项目，本项目负责**上位机**部分：
视觉识别（颜色 / 图标 / 角度）+ 与 STM8 单片机的串口通信 + 操作界面。

## 怎么跑

```powershell
uv sync
uv run python main.py
```

界面右上角点「打开相机」就能看到实时画面和识别结果。
串口那部分要接上 STM8 板子（PD5/PD4，9600 8N1）。

## 目录

```
main.py              入口
ui_main.py           界面：布局、线程桥、相机预览、识别接入
theme.py             配色（4 套方案 × 明暗两版）+ 统一尺寸
camera.py            相机采集（ffmpeg 拉 MJPEG → numpy 帧）
vision.py            识别：HSV 颜色分割 / 摆正 / ORB 认图标 / 角度
proto.py             通信协议编解码（含 21 条自测向量）
comm.py              链路层：握手、重发、心跳、事件
templates/           三个图标模板（ICON1~3.png）
icons_sheet.png      图标总表原图（重新切模板用）

docs/
  通信协议.md              协议规范（v1.4）
  通信模块设计与实现.md     通信部分答辩报告
  界面框架设计与实现.md     界面部分答辩报告
  视觉识别设计与实现.md     视觉部分答辩报告
  相机接入踩坑记录.md       相机接入的完整排查过程（Windows 完整性级别那个坑）

tools/
  cam_grab.py        抓几帧存图，看画质/对焦
  focus_check.py     对焦辅助：实时打印清晰度分值
  color_detect.py    实时取色小工具
  cut_templates.py   从图标总表切出 templates/ICONx.png
  make_test_parts.py 用真图标合成测试图（check_vision 用）
  check_vision.py    识别回归：102 例 + 反例 + 耗时
  check_splitter.py  界面回归：日志拖动、日志配色
  fake_board.py      假单片机（TCP 冒充串口，方便没板子时联调）
  selftest.py        链路层自测（18 项）
  doc_shots.py       重拍文档里的界面截图（不含相机也能拍，画面是合成的）
  theme_preview.py   画配色效果图（只画图，不进界面）
```

## 自测

```powershell
uv run python tools\check_vision.py      # 视觉
uv run python tools\check_splitter.py    # 界面
uv run python proto.py                   # 协议（21 条向量）
uv run python tools\selftest.py          # 链路（18 项）
```

## 环境备注

- Python 3.13（uv 托管），OpenCV 5.1 / CustomTkinter 6 / pyserial 3.5
- 相机 XW500 走 ffmpeg 采集：这台机器上 OpenCV 的 `VideoCapture` 打不开它，
  但 ffmpeg 可以（原因见 `docs/相机接入踩坑记录.md`）
- ffmpeg 需要在 PATH 里，或者放在 `E:\tools\mingw64\bin\`（代码里有兜底路径）
