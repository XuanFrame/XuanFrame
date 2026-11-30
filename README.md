# XuanFrame

輕量的 Windows 影片播放器，重點是**精準到每一格**的剪輯、書籤和播放清單。

作者：XuanBin

## 功能

- **播放**：幾乎所有影片、音樂格式都能播（播放核心是 libmpv），能用顯示卡解碼，省電、不卡
- **一格一格看**：`,` `.` 一格一格前後移動；時間軸可以放大到毫秒
- **剪輯匯出**：設定起點 `[`、終點 `]`，匯出成 MP4、MKV、WebM、GIF、MP3
  - 快速模式不重新壓縮，幾秒完成；精準模式剛好從起點開始
  - 字幕會放進影片當成可以開關的軌道，不會燒進畫面
- **書籤**：時間軸上的紅色 ▼，可以寫備註，匯出時會變成影片章節
- **播放清單與收藏**：拖曳排序、分組收藏、開啟整個資料夾、上一部／下一部、自動播放、循環與隨機播放
- **字幕**：自動挑選語言、載入字幕檔、調整時間、字幕列表（點一下就跳到那句）
- **截圖**：PNG / JPG，可以包含字幕
- **框選範圍**：在畫面上拖出一個框（可以選 16:9、1:1、9:16 等比例），截圖和匯出只輸出框裡的範圍
- **聲音與畫面**：切換音軌、調整聲音延遲、亮度／對比／飽和度、旋轉與翻轉、影片資訊
- **續播**：再開同一部影片時從上次看到的地方接著播；**最近開啟**的影片一鍵打開
- **時間軸預覽**：滑鼠移到時間軸上，就看到那個時間的小圖
- **自訂快捷鍵**、**主題色**（含深色）、**全螢幕工具列**
- 會自動檢查新版，有新版時跳出提示，**你按了才會更新**

## 安裝

到 [Releases](https://github.com/XuanFrame/XuanFrame/releases) 下載最新的 `XuanFrame-Setup-版本.exe`，執行後照畫面操作就好。

- 只能裝在 64 位元的 Windows 10 / 11
- 不需要系統管理員權限（可以只裝在自己的帳號）
- 需要的配件（播放核心、FFmpeg）都已經包在安裝檔裡，不用另外安裝

> 因為安裝檔沒有數位簽章，Windows 可能會跳出「Windows 已保護您的電腦」，
> 按「其他資訊」→「仍要執行」就可以安裝。

## 自己打包

需要：Python 3.10 以上、[Inno Setup](https://jrsoftware.org/isinfo.php)（想做安裝檔才需要）。

1. 下載這個專案
2. 把 `libmpv-2.dll`（[mpv 的 Windows 版本](https://github.com/shinchiro/mpv-winbuild-cmake/releases) 裡的 `mpv-dev` 壓縮檔）
   和 `ffmpeg.exe`（例如 [gyan.dev 的 FFmpeg](https://www.gyan.dev/ffmpeg/builds/)）放進專案資料夾
3. 雙擊 `build.bat`，完成後安裝檔在 `output` 資料夾

只想直接執行的話：`pip install python-mpv customtkinter tkinterdnd2 pillow`，再執行 `python player.py`。

## 授權

XuanFrame 以 **GPL-3.0** 授權釋出，詳見 [LICENSE](LICENSE)。
用到的其他軟體和它們的授權，請看 [THIRD_PARTY.md](THIRD_PARTY.md)。
