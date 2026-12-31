# 同封している MinerU のコードについて

- 出典: OpenDataLab「MinerU」 https://github.com/opendatalab/MinerU （commit 60228aa、2026-12-30 時点）
- 著作権: Copyright (c) Opendatalab. All rights reserved.
- ライセンス: **MinerU Open Source License**（`LICENSE.md`。Apache License 2.0 に追加条件が付いたもの）。
  このフォルダの中のファイルには、omni-markitdown 本体の MIT License ではなく、このライセンスが適用される。
  追加条件の要点（正確な内容は `LICENSE.md`）:
  - 月間利用者が1億人、または月間売上が2,000万米ドルを超える場合は、別に商用ライセンスが必要。
  - このコードを使って第三者にオンラインサービスを提供する場合は、MinerU を使っていることを分かるように表示する。
- `lynxtsr/` と `cell_ocr.py` は LynxTSR（Copyright 2026 B. Sibisrinivas）と RapidDoc を MinerU が改変したもの
  （Apache License 2.0。`lynxtsr/LICENSE` と `lynxtsr/NOTICE`）。

## 原本と変更点

| ここでのファイル | MinerU でのファイル | 変更 |
|---|---|---|
| `rectify.py` | `mineru/backend/analysis/pdf/rectify.py` | 画像の変形を OpenCV に置き換え、読み込み元を変更 |
| `pp_doclayout_v4_base.py` | `mineru/model/layout/pp_doclayout_v4_base.py` | 描画の機能を削除、座標の丸めを `_compat.py` に置き換え |
| `pp_doclayout_v4_onnx.py` | `mineru/model/layout/pp_doclayout_v4_onnx.py` | ログ・進み具合の表示・コマンドを削除、実行部を `_compat.py` に置き換え |
| `reading_order.py` | `mineru/model/layout/reading_order.py` | 変更なし（冒頭の表示だけ追加） |
| `cell_ocr.py` | `mineru/model/table/rec/cell_ocr.py` | 文字の行を探す部分だけを残した |
| `lynxtsr/decode.py` | `mineru/model/table/rec/lynxtsr/decode.py` | 画像処理を OpenCV に置き換え |
| `lynxtsr/grid.py` | `mineru/model/table/rec/lynxtsr/grid.py` | 図・数式のマスと、列の位置の補正を削除 |
| `lynxtsr/main.py` | `mineru/model/table/rec/lynxtsr/main.py` | 行と列を見つける部分だけを残した |

`_compat.py` は omni-markitdown で書いた置き換え用の部品（MIT）。

## モデル

モデルは同封していない。`omni-markitdown --download-models` で
https://huggingface.co/opendatalab/MinerU-4.5_models_onnx （Apache License 2.0）から取得する。
