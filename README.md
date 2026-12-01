# 電子楽器ニュースフィード（静的サイト版）

シンセサイザーなど電子楽器の専門ニュースを、国内外9媒体のRSSから自動収集して
カード型フィードで表示する静的サイトです。カードをタップすると元記事が開きます。

## 収集メディア

- 海外: Synth Anatomy / Synthtopia / Sonicstate / CDM / Matrixsynth / Gearnews
  - Sonicstate は公開RSSがないため Google News の site 検索経由で収集（画像なし）
  - Gearnews はシンセ関連キーワードでフィルタ
  - 海外記事の見出し・抜粋は機械翻訳で簡易日本語訳を表示（原文も併記、トグルで切替可）
- 国内: DTMステーション / ICON / サンレコ
  - ICON・サンレコはシンセ関連キーワードでフィルタ

## 更新の仕組み

```
GitHub Actions（3時間ごと + 手動実行可）
  └─ python build.py
       ├─ 9媒体のRSS/Atomを取得・重複除去・新着順に最大120件
       ├─ 新しい海外記事だけ翻訳（translations.json にURLキーでキャッシュ）
       └─ dist/index.html を生成
  └─ dist/ とキャッシュ（translations.json / images.json）の差分をコミット＆push
       └─ Cloudflare Pages が push を検知して自動デプロイ
```

- `build.py` — 収集・翻訳・HTML生成（Python 3 標準ライブラリのみ）
- `dist/index.html` — 生成物。自完結の単一ファイル（CSS/JS/データを内蔵）
- `translations.json` — 翻訳キャッシュ。消すと全件再翻訳になるので消さないこと
- `images.json` — フィードに画像がない記事向けの og:image 補完キャッシュ
  （WordPress系の抜粋フィードは画像を含まないため、記事ページの og:image を補う）

## Cloudflare Pages への接続手順

1. このフォルダを GitHub リポジトリとして push する。
2. Cloudflare ダッシュボード → **Workers & Pages** → **Create** → **Pages** →
   **Connect to Git** で上記リポジトリを選ぶ。
3. ビルド設定:
   - Framework preset: **None**
   - Build command: **空欄**（生成は GitHub Actions 側で行うため）
   - Build output directory: **`dist`**
4. デプロイが完了すると `xxxx.pages.dev` のURLで公開される。
5. 独自ドメインを付ける:
   - Pages プロジェクト → **Custom domains** → ドメインを追加し、表示される
     向き先（例: `xxxx.pages.dev`）を確認する。
   - **ZoneEdit** 側で CNAME レコードを追加する:
     - ホスト名: 使いたいサブドメイン（例: `news` や `www`）
     - 向き先: `xxxx.pages.dev`
   - ※ ルートドメイン（apex）そのものには ZoneEdit で CNAME を張れない場合が
     あるため、サブドメイン運用を推奨。

## ローカルでの確認

```bash
python3 build.py
# dist/index.html をブラウザで開く
```
