# Changelog

## [Unreleased]

### Added
- ダッシュボードの並びを、画面で変えられるようにした。右上の「レイアウトを編集」(`/?edit=1`)を押すと、本物のカードを見ながら、つかんで動かす(マウス・指)か、矢印のボタンで動かせる。カードごとに幅とグラフか表かを選び、隠したり加えたりでき、グラフを横に並べる数も変えられる。すべてキーボードだけでもできる。保存すると全員の画面に反映され、開いているダッシュボードも自動で変わる。「最初の配置に戻す」を押して保存すると、`config.py` の並びに戻る。編集の途中でほかの人が並びを変えたときは、上書きせずに知らせる。使えるのは、設定ページと同じ人だけ(使えないサーバーでは、ボタンを出さない)
- `config.py` の `dashboard` に、ホーム画面のカードの並びと見せ方を書く `cards`(`DashboardCard`)と、KPI カードの並びを書く `kpis`(`DashboardKpi`)を足した。カードは、並べ替え・非表示(`hidden`)・グラフのあるビューの表での表示(`as_table`)・幅(`width` の `"normal"`・`"wide"`・`"full"`)を書ける。グラフの無いビューもカードにできる。表のカードには、先頭の 6 行(セルの色も)と、表の画面を開く「すべて見る」を出す。900px より狭い画面では、幅に関わらず 1 列に並ぶ。カードを全部隠すと、隠してあることを画面に書く。書かなかったビューと KPI は後ろに続くので、後から `config.py` に足したものも自動で出る。無い名前は読み飛ばし、`monitor-app check` が近い名前を添えて警告する(`dashboard-unknown-name`)。大型表示(`/kiosk`)と `/api/kpis`・`/api/alerts` には効かない
- 画面で変えられる設定のうち、送った項目だけを変えて保存する `PATCH /api/settings` を足した(JSON Merge Patch。`null` はその項目を消し、リストは丸ごと置き換わる)。`revision` は必須。点検・応答・反映は `PUT` と同じで、画面で変えられない項目を送ると `422 INVALID_SETTINGS`
- `GET /api/views/batch` に `head` を足した。`?names=a,b&head=b` で、`b` は先頭の 10 行だけを返す(一部の行なので、アラートは評価しない)
- アラートのルールを、消さずに止められるようにした。`AlertRule` に `enabled=False` と書くと、設定に残したまま評価も通知もしない。発生中に止めると、復帰の通知を出さずにアラートを消す。止めてあるルールの列がビューに無いときは、`monitor-app check` でエラーではなく警告になる
- `config.py` に、発生中のアラートの画面での見せ方を書く `alert_display`(`AlertDisplay`)を足した。レベルごとに、1 件ずつ出す(`"rows"`)・1 行にまとめる(`"summary"`)・出さない(`"off"`。`critical` には無い)を選べる。まとめた行は、押すと 1 件ずつ開く。出さないレベルのアラートはブラウザの通知にも出さず、出ている間はホーム画面に「画面に出さない設定のアラートが N 件あります」とだけ書く。`critical` のアラートの点滅(`blink`。`False` なら枠とランプを点いたままにする)と、大型表示をそのビューに留めるか(`hold_kiosk`)も選べる。評価・メールや Webhook の通知・`/api/alerts` には効かない
- 保存する前のアラートのルールを今のデータで試す `POST /api/settings/alert-preview` を足した。何行のうち何行が当てはまるか、列の今の最小と最大、画面に出る内容を返す。列が無い、数値が無いなどで出ないルールなら、その理由も返す。保存も通知もしない
- `GET /api/kpis` の各 KPI に、値が大きいほど良いかを示す `higher_is_better` と、SQL の実行に失敗したかを示す `failed` を足した

### Changed
- 設定ページと `PUT /api/settings` は、その保存で増えるエラーがあるときだけ保存を止める。これまでは、使っている設定に前からあるエラー(`config.py` に書いた、実行できない SQL のビューなど)が 1 つでもあると、関係の無い変更も保存できなかった。前からあるエラーは、保存した後も知らせる。応答の `issues` の各項目に、保存を止めたかを示す `blocking` が付く。前からあるエラーが残っているときの保存の応答は `200` で、`ok` は `false`
- トップページの「そのほかの画面」に、カードになっていないビューをすべて出す。これまではグラフの無いビューだけで、`dashboard.views` に書かなかったグラフのビューはサイドバーからしか開けなかった
- 同梱の Chart.js を 4.5.1 から 4.6.3 に、API ドキュメント(`/docs`)が読み込む Swagger UI を 5.33.1 から 5.36.0 に更新した。`/redoc` の ReDoc は 2.5.4 のまま(3.x は利用状況の送信が既定で有効なため)
- 依存から pydantic-settings と python-dotenv を外し、環境変数と `.env` を monitor-app が自分で読むようにした。`.env` の書き方(引用符・コメント・`${名前}`)、値の優先順位、変数名の大文字・小文字の扱いは変わらない(`MONITOR_CORS_ORIGINS` だけは、環境変数が `null` のときも環境変数を優先する。これまでは `.env` の値を使っていた)。`MONITOR_BACKUP_DIR='D:\backup\'` のように `'` で囲んだ値が `\` で終わる行は、最新の python-dotenv では読み飛ばされるか、次の行までを値に含めていたが、読めるようにした。表示は 2 つ変わる。書き方の誤った行(引用符の閉じ忘れなど)を読み飛ばすときの警告は、ファイル名と行番号を示す日本語の文になった。`MONITOR_CORS_ORIGINS` が JSON の書き方でないときのエラーは、ほかの設定の誤りも一緒に並べる。`config.py` で `dotenv` や `pydantic_settings` を import しているときと、`uvicorn` を `--env-file` を付けて自分で起動しているときは、`pip install python-dotenv pydantic-settings` で別に入れる。自分のプログラムで `AppSettings` を作るとき、pydantic-settings の引数で使えるのは `_env_file` だけになった(ほかはエラーになる)
- fastapi は 0.165.2 以上を使う(それに合わせて、pydantic は 2.9 以上、starlette は 1.6.0 以上)。2.7.0 で opentelemetry-api を 1.46 より前に限っていた指定は外した(fastapi 0.165.2 以上は、`500` の原因だった opentelemetry-api 1.46.0 とも動く)。同じ環境で OpenTelemetry のトレースを自分で設定しているときは、`pip install -U opentelemetry-api` で 1.45.2 以上にする(それより前の版には、細工したヘッダで応答が止まる脆弱性がある。monitor-app の更新だけでは上がらないことがある。トレースを設定していなければ影響はない)
- リアルタイム更新(SSE)の配信を、sse-starlette から FastAPI に含まれる機能に替えた(入るパッケージが 1 つ減る)。画面の動き、イベントの名前と中身、15 秒ごとの接続の維持、サーバーを止めたときの終わり方は変わらない。`GET /api/views/{view}/stream` を自分で読むプログラムには、行末が CRLF から LF に変わり、`: ping` の行に時刻が付かなくなる(どちらも SSE の仕様どおりで、ブラウザの `EventSource` では差が出ない)。配信の途中でクエリが失敗したときは、接続を途中で切らずに正常に閉じる(ログに ERROR が残るのは同じ)。OpenAPI には、この応答の種類を実際どおり `text/event-stream` と書くようにした(これまでは `application/json`)
- コマンドの引数の読み取りと表示に、typer の代わりに Python の標準ライブラリ(argparse)を使う。typer と、typer だけが使っていた rich・shellingham・markdown-it-py・mdurl・pygments は入らなくなる。`monitor-app --help` などの説明と、引数を誤ったときの表示は、枠と色の無い文字だけになる(`-h` でも説明を出す)。コマンド・オプション・既定値と、実行したときの表示・終了コードは変わらない。ただし、整数のオプションに小数の書き方(`--keep 3.0` など)をすると誤りになり、予期しないエラーは枠の無い Python のトレースバックで表示する。`config.py` で `typer` や `rich` を import しているときは、`pip install typer` で別に入れる
- アラートの出し方を、トップページ・表の画面・大型表示で同じにした。1 件を 1 行に出し、重大さを絵と言葉(「重大」「注意」「お知らせ」)で示す。絵は形も違うので、色が見分けにくくても分かる。行は重い順に並び、色も行ごとに付く(これまでは、重大なものが 1 件でもあると全体が赤くなった)。行の右に、もとの表へのリンクが付く(大型表示では表の名前だけ)。6 件目からは「ほか N 件を見る」にたたみ、スマホの幅では 1 件を 2 段に分ける。設定ページの「レベル」も同じ言葉で選ぶ(これまでは「重大」「警告」「情報」)
- トップページのいちばん上を、見出し「ダッシュボード」・最終更新の時刻・大型表示を開くボタンにした。ボタンは `config.py` に `kiosk` が無くても出る(これまでのリンクは、あるときだけ出ていた)。その下は、アラート・KPI カード・グラフ・「そのほかの画面」(これまでの「ビュー一覧」)・「データ入力」の順に並ぶ。押すと画面が開くカードには、右上に「›」を付けた
- トップページの最終更新の時刻は、データを取れない間、「データを更新できません」と最後に取れた時刻に替わる。アラートが無いときは、見出しの下に「アラートはありません」と出す。アラートのルールが 1 つも無いときと、データを取れない間は出さない(これまでは、ルールが無くても「すべて正常」と出していた)。ブラウザの通知を許可してあれば、トップページを開いているときも通知が出る
- サイドバーの先頭に「ダッシュボード」を足し、大型表示・CSV の取り込み・設定とともに絵を付けた(これまでは、左上の名前を押さないとトップページに戻れなかった)
- KPI カードの目標を、「✕ 未達 目標 0 品目以下」「✓ 達成 目標 75%以上」のように、絵と言葉で示す(これまでは「目標 0 ↓」と色の点で、`↓` が未達を表すことが伝わりにくかった)。値が無いカードには「データがありません」、SQL の実行に失敗したカードには「データを取得できません」と書く(これまではどちらも「—」だけだった)。大型表示の KPI カードも同じ形になり、目標が出る。データを取れない間は、大型表示でも薄くなる
- 表の、数だけの列を右にそろえる(空の値は数えない。先頭の列は行の名前なので、数でも左のまま)。ビューの `align` を書いた列は、これまでどおりその向きにそろえる。どちらも、見出しを値と同じ向きにそろえる(これまでの見出しは、いつも左だった)
- 表・入力フォーム・大型表示の言葉を、初めて使う人にも分かるようにした。表の画面の「更新中」は「自動更新中」、「CSV 出力」は「CSV をダウンロード」、「データテーブル 全 12 行」は「表で見る(全 12 行)」になり、行が無い表には「いまは表示するデータがありません。データが入ると、ここに自動で出ます。」と出す(これまでは `monitor-app sync-sources` の案内)。入力フォームは、空のままでは登録できない欄に「必須」と書き、選択肢の空の項目を「—」から「選んでください」に、戻るリンクを「← 一覧へ」から「← ダッシュボード」に変えた。大型表示のタブの題名は「… — Andon」から「… — 大型表示」になった
- テーマの切り替えのボタンの名前(マウスを重ねたときと、読み上げで出る)を、「画面を暗い色にする」「画面を明るい色にする」にした(これまでは「テーマ切替」)
- ブラウザの通知の見出しに、重大さの言葉(「重大」「注意」「お知らせ」)を出す(これまでは、どれも「異常検知」だった)
- アラートを返す API(`GET /api/alerts`・`GET /api/views/{view}` など)は、もとのビューの見出しを `view_title` で返す
- アラートのルールがあるビューの SQL が失敗して、ルールを確かめられない間は、「データを取得できないため、確認できないアラートがあります」を「注意」の行で出す。どの画面にも `GET /api/alerts` にも出る(これまでは、アラートが 1 件も無いときと見分けられなかった)。Webhook とメールは送らない
- 大型表示は、データを取れない間、時計の下に「データを更新できません」と出す(これまでは、信号灯が灰色になるだけだった)
- グラフの描き方を改めた。棒は 0 から始まる(これまでは縦軸が最も小さい値の近くから始まり、低い棒が消えていた)。折れ線は点と点をまっすぐ結ぶ(これまでは線がふくらみ、越えていない上限を越えて見えることがあった)。上限・下限・目標の線は、グラフの端から端まで、棒の手前に引く(これまでは越えた棒の後ろに隠れ、行が 1 つだと見えなかった)。軸の日付は「12/19」のように短く書き、値の吹き出しには元のまま出す。横軸の名前は、`x_label` が無ければ列の見出しにする(これまでは列名のまま)。大型表示では、軸の数字と凡例が画面の大きさに合わせて大きくなる
- グラフの凡例を、見分ける線が 2 つ以上あるときに出す(トップページのカードにも出る)。名前を押すと、その線を消したり戻したりできる(キーボードでも。消した線を戻す人のいない大型表示では、押しても消えない)。上限・下限・目標は「上限 90」のように、言葉と値で示す(これまでは「UCL」「LCL」)。`config.py` の書き方(`ucl`・`lcl`・`target`)は変わらない。線と棒の色は、色を見分けにくい人にも区別しやすい 5 色に替えた。緑は「良い」、赤は上限・下限と重大だけに使う
- 大型表示で、表が画面に入りきらないときは、下に「ほか 8 行(全 17 行)、3 列(全 10 列)」と出す(これまでは、行や列の途中で切れて、スクロールバーだけが出ていた。途中で切れた数は、別の数に見える)。誰かが表を動かしている間は切り替えず、手を止めると、次の切り替えの時刻に先頭の行へ戻る
- 大型表示の文字の大きさを、画面の短いほうの辺で決めるようにした。縦に置いた画面でも、横に置いたときと同じ大きさになる(これまでは高さだけで決めていたため、縦に置くと文字が大きすぎた。1080×1920 の画面に出るデモの表は、2 行から 15 行に増える)。小さな画面でも読めるように、下限も決めた
- グラフに描くデータが無いときは、空の目盛りの代わりに「読み込み中」「データがありません」「データを取得できません」と出す
- 設定ページのタブ「大型表示・ダッシュボード」を「大型表示」にした。「トップページのグラフ」の欄(グラフの選択と、1 行に並べる数)は「レイアウトを編集」に移し、設定ページの右上からも開けるようにした
- `message` を書いていないアラートのルールは、列の見出しと条件から作った文で出す(「温度(℃)が 80 より大きい行があります」。見出しが無ければ列名を使う)。これまでは `temp_trend.temp > 80.0` のような式だった。画面のほか、メール・Webhook・サーバーのログに届く本文も変わる。復帰の通知の本文は `「温度(℃)が 80 より大きい行があります」は解消しました` の形になる(文を書いたルールでも、文をかぎ括弧で囲む)。件名は変わらない

### Fixed
- リアルタイム更新の画面が開いていても、サーバーが止まるようにした。次の 2 つの止め方では、画面を閉じるまで止まらなかった。`create_app()` のアプリを別のスレッドの uvicorn で動かし、`server.should_exit = True` で止めたとき。uvicorn を `--limit-max-requests` を付けて起動し、リクエスト数の上限に達したとき
- `monitor-app migrate --dry-run` は、接続先のデータベースにつながらないとき、`migrate` と同じく「データベースエラー: …」と接続先を確かめる案内を出して終了コード 1 で終わる(これまでは `check` 向けの「表定義を読めないため、config.py との照合を省きました」を案内なしで出していた)
- ブラウザの通知に、新しく出たアラートの文を出す(これまでは、前から続いている重大なアラートがあると、その文を出していた)。同じ列・同じ文でレベルだけが違うアラートが増えたときも通知する(これまでは出なかった)
- 大型表示は、重大(`critical`)なアラートが出たら、そのアラートのビューへすぐに移って留まる(これまでは、そのとき映していたビューで止まり、異常の出ている表が映らないことがあった)。重大なアラートのビューが複数あれば、その間を順に切り替える。`KioskConfig(views=...)` に入れていないビューのアラートでは止まらず、いつもどおり切り替える。アラートの間も、下のビュー名を押すとそのビューを映し、次の切り替えで戻る。重大なアラートのビューのデータを取れない間は、そこに留まらず、ほかのビューも順に映す
- 画面で変えたビュー・KPI・グラフを後から `config.py` で消しても、画面で変えたほかの設定は使い続ける。これまでは、消したビューのタイトルを変えてあっただけで、画面で変えた設定のすべてが効かなくなり、`config.py` の設定だけで起動していた。今は消したものへの変更だけを外し、外したものを設定ページとログで知らせる。保存した内容は書き換えないので、`config.py` を元に戻せばまた効く
- 発生中のアラートのレベルかメッセージを画面で変えたとき、保存したらすぐ新しい内容で出す(これまでは、次にデータを確かめるまで前の内容で出ていた)
- SQL が `--` のコメントで終わるビューで、行数を絞る取得(`max_rows`、`GET /api/views/{view}?limit=`)が `500` になっていたのを直した。PostgreSQL のドライバが pg8000 のときに、余りを求める `%` のある SQL で同じように失敗していたのも直した
- `GET /api/views/batch` は、一部のビューのクエリが失敗しても、ほかのビューを返す。失敗したビューの名前は `failed` に並べる(これまでは全体が `500` になり、トップページのグラフが 1 つも出なかった)。トップページでは、そのビューのカードに「データを取得できません」と出す。エラーはこれまでどおりサーバーのログに出すが、同じビューの失敗は、直るまで 1 回だけにする。データベースにつながらないときは、これまでどおり全体が失敗する
- 設定ページで、大型表示やトップページのグラフの一覧に入っているビューを消したりグラフをやめたりすると、「ビュー 'x' が views に存在しません」などのエラーになり、保存できなかった。その一覧からも一緒に外す
- 空白の無い長い名前(タイトルを書いていないビューの `defect_rate_by_line_…` など)があると、トップページがスマホの幅より広くなり、横にずれた。カードの中で折り返す

## [2.7.0] - 2026-12-04

### Added
- `monitor-app check` は、`sources` の `mapping` に取り込み先のテーブルの列でないキーがあると警告する(`source-mapping-column`。これまでは何も表示せず、その対応付けは取り込みで無視されて列が空のままだった)。ヒントで向き(列名 → ソースのキー)を示し、値が列名のときは逆向きに書いた誤りではないかを知らせる。警告なので `check` の終了コードは変わらないが、`--strict` では 1 になる

### Removed
- `runserver`・`serve`・`demo` をこの PC の外から開けるアドレス(`0.0.0.0` など)で待ち受けたとき、`/.dockerenv` か `/run/.containerenv` があると出していた「コンテナの外からは http://<ホストの IP アドレスまたは名前>:<公開したポート>/ で開けます」の案内。2.6.0 で Docker イメージの提供をやめたため、今はどこで動かしても「ほかの PC からは http://<ホスト名>:<ポート>/ … で開けます」と、ほかの PC から開く URL を示す

### Fixed
- 置換のフォルダ監視(`MONITOR_INGEST_WATCH=true`・`MONITOR_INGEST_MODE=replace`)が CSV の行を読み飛ばしたとき、サーバーのログに「products.csv 3行目: 'abc' を float に変換できません」のように、ファイル・行番号・理由を 1 行ずつ警告として出す(これまでは `imported products: 3 rows (skipped 2)` だけで、どの行がなぜ読み飛ばされたかは `import-csv` と画面のアップロードにしか出なかった)。変換できない値・列の制限を超える値・CSV として読めない行が対象。ファイルが変わったときに 1 回だけ出し、変わらないあいだは繰り返さない。画面のアップロードでも同じ警告がサーバーのログに出る。`import-csv` の表示はこれまでどおり(同じ警告を 2 回は出さない)
- 新しく入れたときに、すべてのページと API が `500` になることがあった。依存の opentelemetry-api の 1.46.0(2026-12-04 公開)が fastapi と合わないため。opentelemetry-api を 1.46 より前の版に限った
- procdiag プリセット(`findings_json` を指定したとき)で取り込んだ診断所見の検知開始(`start_ts`)と検知終了(`end_ts`)がどの所見でも空だったのを、findings JSON の `detected_at` の 2 つの時刻(epoch 秒)が入るようにした。診断所見のビューは、同じ深刻度の所見を検知開始の新しい順に並べる。プリセットの `mapping` が、この 2 列だけ逆向き(ソースのキー → 列名)に書かれていた。取り込み済みの所見には、procdiag が findings JSON を書き直した次の取り込みで時刻が入る
- `monitor-app demo` を起動して約 1 分半後に入荷が届くと、安全在庫のバナーが消えるようにした(起動した時刻によっては、およそ 6 回に 1 回、ほかの品目も安全在庫を割っていて、バナーの件数が 2 件から 1 件に減るだけだった)。デモの入荷は、同じ品目につき 1 日 1 便から 1 時間に 1 便までになり、発注点を下回った品目には安全在庫を割る前に次の便が届く。入荷が小分けになるため、起動した直後の期限の近いロットのバナーは 1〜2 件から 2〜3 件になる。`startproject --template warehouse` で作るデータも、安全在庫を割っている品目は 1 つになる
- 主キーを自動で採番しない表(主キーが文字列・日付などの表と、外部キーでもある整数の主キーの表)に、表の API(`POST /api/tables/{table}`)と入力フォーム(`/form/{table}`)から行を追加できなかったのを直した。API は送られた主キーを捨てていたため、追加がいつも 409(「必須の列に値がありません」)で失敗し、フォームには主キーの欄が無かった。今は送られた主キーで行を追加する。主キーが無い・空のときは、その列を示す 422(`INVALID_PAYLOAD`)、同じ主キーの行が既にあるときは 409(`CONFLICT`)を返す。フォームは主キーの欄を必須の欄として出す(`FormDef.labels` の表示名が効き、`FormDef.fields` に無くても先頭に出す)。自動採番の整数の主キーはこれまでどおりで、API は送られた主キーを無視して新しい番号を振り、フォームは主キーの欄を出さない(`FormDef.fields` に並べても出さない)。`PUT` は URL の主キーの行を変え、主キーは変えない(これまでどおり)
- `monitor-app check --data` と `import-csv` は、外部キーでもある整数の主キーを「自動採番」と扱っていた。CSV にその列が無いと、`check` は情報ではなく警告を出し、`import-csv` の要約は「(主キー・自動採番)」ではなく「(主キー)」と示す
- `monitor-app sync-sources` は、取り込めないソースがあると終了コード 1 で終わる(これまでは警告を出すだけで、「✅ 同期完了」と表示して終了コード 0 で終わり、cron や CI から取り込みの失敗に気付けなかった)。ほかのソースはこれまでどおり取り込む。取り込めなかったソースは「エラー — 理由」の行で示し、最後に「❌ 取り込めなかったソースが 1 件あります: 名前(ほかのソースは取り込み済み: 合計 N 行)」と表示する。ファイルがまだ無いソースは失敗にせず、そのソースの行に「ファイルがまだありません」と出す。フォルダに入る権限が無いなどでファイルを確かめられないソースも失敗にする(Python 3.14 では、これまで「ファイルが無い」と同じに扱われ、何も知らせなかった)。フォルダの監視(`MONITOR_INGEST_WATCH`)も、読み取れなかったソースを `/api/health` の `last_error` に出す(`SourceReadError`。フォルダに入る権限が無いときは `PermissionError`。これまでは警告のログだけで、例外で止まったときにしか出なかった)
- `kind="jsonl"` のソースは、UTF-8 として読めない行(Shift_JIS で書いた行など)と、4,300 桁を超える整数を含む行を、その行だけ読み飛ばし、続きの行を取り込む(これまではその行で毎回取り込みが失敗し、以後の行も取り込まれなかった)。`sync-sources` も失敗にしない。読み飛ばした行(JSON として読めない行・object でない行も)の警告に、ファイルの何行目かを出す
- `kind="json"` のソースは、UTF-8 でないファイルと、4,300 桁を超える整数を含むファイルを、ほかの読めない JSON と同じく「JSON 読み込み失敗」として扱う(これまでは例外のまま伝わり、警告の文がほかの読めない JSON と違った)
- サーバーの起動時(`runserver`・`serve`・`demo`・`uvicorn monitor_app.main:app_factory --factory`)に、環境変数と読み込んだ `.env` にある、設定として読まれない `MONITOR_*`(`MONITOR_API_KYE` のような綴りの誤り)を、`monitor-app check` と同じ文と候補でログに警告する(これまでは `check` だけが知らせ、起動時は黙って無視していた)。警告だけで、起動は止めない。`demo` は `.env` を読まないため、環境変数だけを見る
- `monitor-app check` と起動時の警告は、このリポジトリの git フック(`scripts/check_commit_identity.py`・`scripts/check_ai_traces.py`)が読む `MONITOR_ALLOWED_EMAILS`・`MONITOR_AI_TRACE_EXTRA` を「monitor-app の設定ではありません」と知らせない(これまでは開発の手順どおりに export すると `check` が警告し、`check --strict` が失敗した)
- `monitor-app check` は、ほかのコマンド(`runserver`・`import-csv`)が止まる接続 URL を、同じ文と案内のエラーにする(終了コード 1)。`postgres://` には `postgresql+psycopg://`(psycopg が無ければ `postgresql+pg8000://`)への書き換えを、`mysql://` のように同梱していないドライバを使う URL には同梱のドライバを案内する(これまでは「データベースの表定義を読めない」警告だけで `✅ OK`、終了コード 0 だった。ドライバ名を誤った SQLite の URL は、DB のファイルがまだ無いと警告も出なかった)。パスワードの `@` をエンコードしていない URL などの解釈できない URL も、ほかのコマンドと同じ文と案内にした(これまでの案内は、psycopg が無くても `postgresql+psycopg://` を勧めていた)
- SQLite で int の列に 64 ビットに収まらない整数(9223372036854775807 より大きい・-9223372036854775808 より小さい値)を送ると、API(`POST /api/tables/{table}`・`PUT /api/tables/{table}/{id}`・`POST /api/ingest/{table}`・入力フォーム)は列名・値・範囲を示す `422 INVALID_PAYLOAD` を、URL の id なら `404 RECORD_NOT_FOUND` を返す(以前は `500 INTERNAL_ERROR`)。CSV の取り込み(`import-csv`・アップロード・フォルダ監視)と `sources` はその行だけを警告を残して読み飛ばし(CSV の警告は行番号と列名つき、`sources` の警告はソース名と列名つき)、残りを取り込む(以前は取り込み全体が失敗し、フォルダ監視は同じ CSV の取り込み直しを繰り返していた)。`monitor-app check --data` も、SQLite でこの値の行を警告する。PostgreSQL / MySQL の API も、長すぎる文字列・範囲外の整数の 422 で取り込みと同じく列名・値・列の制限を示す(以前は「数値が列の範囲を超えています」などの、値を示さない文)
- DB を使うコマンド(`migrate`・`migrate --dry-run`・`import-csv --if-empty`・`sync-sources`・`backup`・`restore`)も、エンジンを作れない接続 URL(`postgres://`・`mysql://`・ドライバ名を誤った SQLite の URL・パスワードの `@` をエンコードしていない URL)を、`import-csv`・`runserver` と同じ文と書き換えの案内で、終了コード 1 で止める。これまでは `migrate --dry-run` は案内の無い「表定義を読めない」エラー、`migrate` はドライバ名を誤った SQLite の URL で DB のファイルがまだ無いと「移行は不要です」と表示して終了コード 0、`sync-sources` は sources が無いと接続 URL の誤りを知らせずに終了コード 0 で終わり、`backup`・`restore` は「SQLite だけに対応」や「データベースファイルがありません」などの別の理由で止まっていた。パスワードはどの出力にも出さない
- タイムゾーンのずれを付けた日時のうち、現地時刻に直すと 1〜9999 年を外れる値(`9999-12-31T23:59:59-01:00` など)を、ほかの日時として読めない値と同じく扱うようにした。CSV の取り込み(`import-csv`・アップロード・フォルダ監視)と `kind="json"`・`kind="jsonl"` のソースはその行だけを警告を残して読み飛ばし、残りを取り込む(以前は `import-csv` がトレースバックで止まり、アップロードは `500 INTERNAL_ERROR`、フォルダ監視は同じ CSV の取り込み直しを繰り返し、ソースはすべての行を取り込まなかった)。`monitor-app check --data` もこの値の行を「datetime へ変換できない値」として示す(以前は「CSVの点検を最後まで実行できませんでした」)。SQLite の日時の列にほかのツールがこの値を書いていても、表の一覧の API は `500` にならず文字列のまま返す
- `GET /api/tables/{table}`・`GET /api/views/{view}` の `?limit=`・`?offset=` と `GET /api/audit` の `?limit=` に、DB が受け付けない大きな値(9223372036854775807 を超える値)を送ると、ほかの読めない値と同じく `422` を返す(以前は `500 INTERNAL_ERROR`)。上限はどの DB でも LIMIT・OFFSET に使える符号付き 64 ビットの整数の最大値。`GET /api/audit` の `?limit=` は表・ビューと同じく 1 以上に限った(以前は SQLite で負の値が「件数の制限なし」になり、すべての履歴を返していた。0 は空の一覧を返していた)

### Upgrade notes
- **2.6.0 を新しく入れた場合**: 2026-12-04 に公開された opentelemetry-api 1.46.0 と組み合わさると、すべてのページと API が `500` になる(「Fixed」を参照)。2.7.0 に上げると直る(2.7.0 は opentelemetry-api を 1.46 より前に限る)
- **`GET /api/audit` の `?limit=`**: `0` と負の値は `422` になった(以前は `0` で空の一覧、SQLite の `-1` で全件)。全件がほしいときは、十分に大きな値を指定する

## [2.6.0] - 2026-11-15

> 「現場の画面で表とダッシュボードを一目で読め、少ない依存で動く」ことを目標にしたリリース。画面を簡素な見た目にし、表とダッシュボードを画面の幅いっぱいに使うようにした(1440x900 の画面で在庫の一覧に見える行は 8 行から 20 行)。大型表示は画面の幅いっぱいに広がり、警報のバナーを塗りつぶしにした。同梱の Bootstrap の CSS と uvicorn の高速化のパッケージを外し、Docker イメージの提供をやめた。既存のプロジェクト・`config.py`・DB・REST API はそのまま動く。CLI では `monitor-app deploy` の対象 `docker` が無くなった。挙動が変わる点は「Changed」と「Removed」、更新するときの注意は「Upgrade notes」を参照。

### Changed
- 表とダッシュボードは画面の幅いっぱいに使い、表のセルは折り返さない(2.5.0 では本文の幅を 960px に固定し、セルが折り返していた)。1440x900 の画面で在庫の一覧(`monitor-app demo` の `/table/stock_list`、アラートのバナーが出ている状態)に見える行は 8 行から 20 行になった(行の高さは 68px から 31px)。入力・設定・CSV の取り込みの画面は、入力欄が長くなりすぎないよう本文の幅を 960px までに抑える
- 画面の見た目を簡素にした。薄い灰色の地に、枠線の無い白いカード(大きめの角丸と淡い影)を置き、サイドバーとヘッダーは地と同じ色にした(2.5.0 では白で、地との境に線があった)。色は状態・リンク・主な操作にだけ使う。KPI の状態は左端の色の帯の代わりに右上の点で示す。ダッシュボードのアラートの一覧は、スマホの幅では 1 文として折り返し、最終更新の時刻を次の行に出す。グラフは縦の目盛り線と軸の線を消し、凡例を小さな丸にした(ダークテーマでも凡例の文字が読める)。ダークテーマでは日付の入力欄などブラウザの部品も暗い色で描く。HTML の id と JS が使うクラス名、セルスタイルの色のクラス(`bg-*`・`text-*`・`fw-bold`)、テーマの設定(ライト・ダーク)は変わらない(サイドバーのリンクと本文の枠のクラス名は変わった。「Upgrade notes」を参照)
- 大型表示もほかの画面と同じ色を使い、警告と異常のバナーを黄と赤の塗りつぶしにした(2.5.0 では淡い色の地に色の文字)。信号灯と画面の枠の点滅はこれまでどおり
- 入力フォームの欄を格子に並べた(広い画面では 1 行に複数の欄が並ぶ)
- 画面の枠の絵文字(📺 📤 ⚙️ 📝 ⬇ 🌙 ☀️ 🔔)を外した。トップページの入力フォームへのリンクは「📝 <フォームの名前>」から「<フォームの名前>」に、表の画面の「⬇ CSV」は「CSV 出力」になり、テーマの切り替えのボタンは絵文字の代わりに SVG のアイコンにした
- 同梱していた Bootstrap の CSS(`bootstrap.min.css`、約 230 KB)を外した。外したこと自体では画面の見た目は変わらない(全画面のスクリーンショットを、ライト・ダーク・スマホの幅で外す前と画素単位で比べて確かめた)。セルスタイルで使う色のクラスと太字の `fw-bold` は、`app.css` が Bootstrap 5.3 と同じ値で定義する
- 依存を減らすため、uvicorn を `uvicorn[standard]` ではなく `uvicorn` だけで入れるようにした。uvloop・httptools・watchfiles・websockets・PyYAML が入らなくなり、サーバーは Python 標準の asyncio と h11 で動く(手元の計測では 1 リクエストあたり 0.1〜0.3 ミリ秒遅く、同時 20 接続での処理量は最大で約 9% 下がる)。`runserver --reload` は uvicorn 同梱の StatReload(0.25 秒ごとに `.py` の更新時刻を見る)で再起動する
- `monitor-app deploy` で対象を指定しないときは、この OS 向けの起動ファイル(Linux なら systemd、Windows なら windows)だけを書き出す(2.5.0 では Docker 用のファイルも書き出していた)。それ以外の OS(macOS など)では何も書かずに、選べる対象(`systemd` / `windows` / `all`)を示して止まる

### Removed
- Docker イメージと、その GHCR(`ghcr.io/mikawa-bushi/monitor-app`)への公開。2.5.0 からは公開に失敗していて、公開されている最新のイメージは 2.4.0 のまま
- `Dockerfile`・`compose.yaml`・`.dockerignore`・`docker/`(エントリポイントとヘルスチェック)
- `monitor-app deploy` と `startproject --deploy` の対象 `docker`(`compose.yaml` と `.dockerignore` の生成)。指定すると「不明な対象です」で止まる
- 何もマウントしないイメージで倉庫在庫のデモを起動し、空のフォルダをマウントしたイメージでサンプルのプロジェクトを書き込む動き(手元では、デモは `monitor-app demo`、デモと同じプロジェクトは `startproject NAME --template warehouse`、サンプルのプロジェクトは `startproject NAME`)

### Fixed
- 大型表示が画面の幅の一部しか使っていなかったのを、幅いっぱいに使うようにした。サイドバーのための横並びのレイアウトが、大型表示とログインの画面にもかかっていた
- 入力フォームの「日時」(`datetime-local`)の欄だけ、ほかの欄と違うブラウザの既定の見た目だったのを、ほかの欄とそろえた

### Upgrade notes
- **画面の HTML の変化**: 画面の枠の絵文字を外し(「Changed」を参照)、サイドバーのリンクのクラス名を `nav-link` から `side-link` に、本文の枠(`<main>`)のクラス名を `container` から `page` に変えた。トップページのフォームへのリンクを「📝」で探すなど、画面の HTML や文字を文字列やクラス名で確かめている外部のテスト・監視・独自の CSS は、新しい文字とクラス名に合わせる
- **Bootstrap の CSS を同梱しなくなった**: `config.py` のセルスタイル(`css_class`)の色のクラスと太字の `fw-bold` は、これまでと同じ見た目で使える(背景色 `bg-primary`・`bg-secondary`・`bg-success`・`bg-danger`・`bg-warning`・`bg-info`・`bg-light`・`bg-dark`・`bg-white`、文字色 `text-primary`・`text-secondary`・`text-success`・`text-danger`・`text-warning`・`text-info`・`text-light`・`text-dark`・`text-white`・`text-black`・`text-muted`・`text-body`、太字 `fw-bold`)。それ以外の Bootstrap のクラス(`text-end`・`text-bg-danger` など)は効かなくなる。寄せ・文字の大きさは `CellStyle` の `align`・`font_size` で指定する
- **uvicorn の高速化のパッケージが入らなくなった**: 使うには monitor-app と同じ環境に `uvicorn[standard]` を入れる(pip なら `pip install "uvicorn[standard]"`、pipx なら `pipx inject --force monitor-app "uvicorn[standard]"`、uv なら `uv tool install monitor-app --with "uvicorn[standard]"`)。入っていれば uvicorn が設定なしで uvloop・httptools・watchfiles を使う。uvicorn を直接起動して YAML のログ設定(`--log-config *.yaml`)を読ませる場合も、PyYAML を入れるためにこれが要る
- **Docker で動かしていた場合**: 公開されている最新のイメージは 2.4.0 のままで、今後は更新しない。続けて使うには、pipx か uv で入れて(`pipx install monitor-app` か `uv tool install monitor-app`)、プロジェクトのフォルダで `monitor-app deploy` を実行し、systemd か Windows のタスクで起動する。プロジェクトのフォルダ(`config.py`・`.env`・`instances/`)はそのまま使える(Docker Desktop で `instances/` を名前付きボリュームにしていたなら、先に `docker compose run --rm monitor-app backup` で `backups/` に取り出し、`monitor-app restore` で戻す)。削除した `compose.yaml` はすべてのインターフェースで待ち受けていた(`MONITOR_HOST=0.0.0.0`)が、ネイティブ実行の既定はこの PC だけで待ち受けるので、ほかの PC から画面を開くには `.env` に `MONITOR_HOST=0.0.0.0` を書く(`monitor-app deploy` の次の手順も同じことを示す)。`.env` の `TZ` はもう効かず、OS のタイムゾーンが使われる。PostgreSQL を compose の `db` サービスで動かしていたなら、`MONITOR_DATABASE_URL` のホスト名 `db` を実際のホストに変える。`.env` の `MONITOR_IMAGE`・`MONITOR_IMAGE_TAG`・`MONITOR_PROJECT_DIR`・`MONITOR_DEMO_DIR` は消してよい(残すと `monitor-app check` が monitor-app の設定ではないと警告する)

## [2.5.0] - 2026-11-08

> 「準備なしで試せて、ブラウザから設定の編集と CSV の取り込みができる」ことを目標にした機能リリース。架空の物流センターの在庫画面を開く `monitor-app demo`、同じ内容でプロジェクトを作る `startproject --template warehouse`、`config.py` を書き換えずにビュー・KPI・アラートなどを編集する設定ページ(`/settings`)、ブラウザからの CSV のアップロード(`/upload`)、管理の機能だけに使う鍵 `MONITOR_ADMIN_KEY` を含む。既存のプロジェクト・`config.py`・DB・REST API・CLI はそのまま動く。挙動が変わる点は「Changed」、更新するときの注意は「Upgrade notes」を参照。

### Added
- **設定ページ(`/settings`)** — 表示(アプリの名前・見出し・更新の間隔と方式)・ビュー(タイトル・SQL・列の見出し・セルの色分け・グラフと管理限界線)・KPI・アラート・大型表示・ダッシュボードを、`config.py` を書き換えずに画面で編集する。ビュー・KPI・アラートの追加と削除もできる。テーブルの定義・`sources`・favicon は対象外(`config.py` で変える)
  - 保存するとサーバーを止めずに反映する(ビューのキャッシュを捨て、アラートのルールを差し替え、初めてアラートを定義したら評価を始める)。開いている画面は、応答の `X-Monitor-Config` ヘッダ(SSE では `reload` イベント)で設定が変わったことを知って読み直す(大型表示も追従する。作業者の入力フォームは読み直さない)
  - 保存するのは `config.py` との差分だけ(JSON Merge Patch)で、DB の内部テーブル `_settings` に置く(再起動しても残り、SQLite のバックアップにも入る)。画面で変えていない項目は `config.py` の値を使う。「config.py の設定に戻す」で差分を消す。`config.py` を変えて差分を重ねられなくなったときは `config.py` の設定だけで起動し、設定ページで知らせる
  - 保存の前に `monitor-app check` と同じ点検(SQL の空実行・アラートとグラフの列・通知先)を行い、エラーがあれば保存しない(`422`)。画面が読み込んだ後にほかの人が保存していたら上書きしない(`409`)。`MONITOR_AUDIT_ENABLED=true` なら変更を監査ログに残す
  - API: `GET/PUT/DELETE /api/settings`・`POST /api/settings/check`
- **CSV のアップロード(`/upload`・`POST /api/upload/{table}`)** — ブラウザから CSV を選んでテーブルに取り込む。`monitor-app import-csv` と同じ処理(文字コードの自動判別・見出しの表記ゆれ・1 トランザクション・列が丸ごと無い CSV での置き換えの拒否と `force`)。追記と置き換えを選べる。送ったファイルはサーバーに残さず、監査ログ(`action=import`)に残す
- **`MONITOR_ADMIN_KEY`** — 管理の機能(設定の編集・CSV のアップロード)だけに使う鍵。設定すると管理の機能はこの鍵でだけ使え、`MONITOR_API_KEY` を渡した作業者・閲覧者は設定を変えられない。この鍵でログインすると閲覧・書き込みもできる。未設定なら管理の機能は `MONITOR_API_KEY` で使え、どちらの鍵も無ければこの PC からだけ使える(LAN やリバースプロキシの先に公開しているときは使えない)。`monitor-app check` と起動時のログは、説明用の値・短すぎる管理者の鍵と、`.env` の綴りの誤り(エラー)も知らせる
- ログインの画面は、ログインの後に元の画面へ戻る(`/login?next=/settings`。アプリ内のパスだけ)
- **`monitor-app demo`** — 準備なしで、架空の物流センターの在庫画面を開く(`--host`・`--port`・`--open`)。在庫は入出庫の台帳を SQL で合計して求め、4 秒ごとに入荷・出荷・移動を足すので、KPI・グラフ・アラートがひとりでに動く。データは起動した日時を基準に作り(7 日分)、一時的な SQLite に入れて終了時に消す。作業フォルダの `.env` は読まず、メール・Webhook・バックアップ・フォルダ監視は使わない
- **`startproject --template warehouse`** — デモと同じ `config.py`・マスタ・7 日分の架空のデータでプロジェクトを作る(入出庫の自動発生はなし)
- **`FormDef(title=...)`** — 作業者の入力フォームの名前。フォームの見出し・ブラウザのタブの題名・トップページのリンクに出る。未指定なら今までどおり「<テーブル名> の入力」(タブの題名だけは「<テーブル名> 入力」から見出しにそろえた)。デモと雛形のフォームにも名前を付けた(`入出庫の入力`・`注文の入力`)

### Changed
- Docker イメージを何もマウントせずに起動すると、サンプルのプロジェクトの代わりに倉庫在庫のデモ(`monitor-app demo`)を起動する。`--host`・`--port` はデモに渡す。空のフォルダをマウントしたときはこれまでどおりサンプルのプロジェクトを書き込む

### Security
- 管理の機能は、Cookie で認証した要求と鍵なしの要求について、ほかのサイトのページから送られたもの(`Sec-Fetch-Site: cross-site`・`Origin` の不一致)を断る(CSRF)
- 画面から保存するビュー・KPI の SQL は、`;` を含むものを断る(文字列・コメントの中も。末尾の `;` は除く)。PostgreSQL / MySQL の読み取り専用の制限は 1 つのトランザクションにしか効かず、psycopg・mysqlclient では 1 回で複数の文を送れるため。引用・コメントの読み方は DB ごとに違うので、引用の外かどうかでは判定しない。KPI の表示形式は値の書式だけを許す(`{0.__class__}` のような属性・添字の読み取りを断る)。新しいビュー・KPI の名前に URL や SQL を壊す文字を使えない。`config.py` に書いたものは対象外
- CSV のアップロードで送られたファイル名は、どの OS でも Windows の規則でフォルダとドライブを取り除いて一時フォルダに置く(Windows で `D:config.py` のような名前が一時フォルダの外を指し、プロジェクトのファイルを書き換えないように)。`:` を含む名前・`CON` などの装置の名前はテーブル名の `.csv` にする
- KPI の評価で 1 つが失敗して取り消した後、PostgreSQL / MySQL では読み取り専用の制限が外れたまま残りの KPI を実行していたのを、かけ直すようにした

### Fixed
- KPI の表示形式が値を整形できない形(`{}{}` など)のとき、`/api/kpis` が 500 になっていたのを、値をそのまま表示するようにした
- グラフの凡例に列名(`shipped` など)が出ていたのを、ビューの列の見出し(`labels`)を使うようにした(見出しの無い列は列名のまま)
- 一時フォルダのパス(`TMPDIR` など)に `?` が含まれるとき、`monitor-app demo`・`serve` が DB を一時フォルダの外に作って終了後も残していたのを、案内を表示して止めるようにした

### Upgrade notes
- **何もマウントしない Docker**: サンプルのプロジェクトの代わりに倉庫在庫のデモが開く(データは一時的な DB に入り、終了すると消える)。サンプルのプロジェクトを使うには、空のフォルダを `/project` にマウントする。空のフォルダには、これまでどおりサンプルのプロジェクトを書き込む(例: 空のフォルダで `docker run -p 9990:9990 -v "$PWD":/project ghcr.io/mikawa-bushi/monitor-app`)
- **設定ページと CSV のアップロード**: `MONITOR_ADMIN_KEY` も `MONITOR_API_KEY` も無ければ、この PC からだけ使える。LAN・Docker・リバースプロキシの先に公開しているサーバーで使うには、`.env` にどちらかの鍵を書く。`MONITOR_API_KEY` だけを設定していると、その鍵を渡した作業者も設定を変え、CSV で表を置き換えられる。作業者に変えさせないなら、別の `MONITOR_ADMIN_KEY` を設定する
- **`title` の無い `FormDef`**: ブラウザのタブの題名が「<テーブル名> 入力」から「<テーブル名> の入力」に変わった(見出しとトップページのリンクは変わらない)。タブの題名で画面を見分けている場合は、新しい題名に合わせる

## [2.4.0] - 2026-10-27

> 「誰でも手元ですぐ動かせて、速く、簡単に公開できる」ことを目標にした機能リリース。設定ファイルなしでダッシュボードを開く `monitor-app serve`、SQLite の WAL 化とストリーミング取り込み・共有キャッシュによる高速化、Docker イメージと `monitor-app deploy`(API キーの生成つき)、バックアップ・保持期間・`check` の強化、公開時のセキュリティの強化を含む。既存のプロジェクト・`config.py`(v1 の dict 形式も)・DB・REST API・CLI はそのまま動く。挙動が変わる点は「Changed」、更新の手順は「Upgrade notes」を参照。

### ハイライト
- **設定なしで始める** — `monitor-app serve ./csv-folder`(`uvx monitor-app serve ...` ならインストールも不要)で、CSV から列の型・主キー・グラフ・KPI を推論してダッシュボードを開く。`startproject --from-csv` でそのままプロジェクトにできる
- **速い** — 100 万行の CSV の取り込みが約 1.3 倍速く(6.0 秒 → 4.7 秒)、メモリは 584 MB → 約 60 MB。同じ 1 万行のビューへの同時 30 リクエストが約 40 秒 → 約 40 ミリ秒。追記監視は 100 万行の CSV でも追記分を約 1 ミリ秒で取り込む
- **Excel の CSV にそのまま対応** — cp932(Shift_JIS)の自動判別、`2026/10/21 8:00` 形式の日時、見出しの表記ゆれ、Excel 向けの BOM 付きエクスポート(`?bom=1`)
- **既定で安全** — `runserver --import-csv-if-empty` で画面から入力した行が再起動後も残る。列を失う置き換えは中止し、`monitor-app check` が設定・SQL・`.env` の誤りを起動前に見つける
- **公開が簡単** — `docker run -p 9990:9990 ghcr.io/mikawa-bushi/monitor-app`(amd64 / arm64)、`monitor-app deploy` で Docker Compose・systemd・Windows タスク スケジューラの起動ファイルと API キーを生成、リバースプロキシのサブパス配信、`/api/health` での死活監視
- **安全に公開** — 空の API キーで認証を回避できた問題の修正、期限つきのログイン、DNS リバインディング対策(`MONITOR_ALLOWED_HOSTS`)、SMTP の証明書の検証、CSV・Excel のエクスポートでの数式の無害化、権限を捨てて動くコンテナ
- **データを守る** — `monitor-app backup` / `restore`(壊れた DB の復旧にも)、定期バックアップ、`Retention` による古い行の自動削除、`monitor-app migrate`

### Added
- **`monitor-app serve [PATH...]`** — config.py なしで、CSV のフォルダ(または同じフォルダの CSV ファイル)からダッシュボードを開く
  - 列の型はデータから推論する(整数・小数・真偽値 `TRUE/FALSE/yes/no`・日付・日時)。`0012` のように先頭が 0 のコードや 2^53 を超える数値は文字列のまま、`0/1` は数値のまま
  - 重複のない整数の `id` を主キーにし、なければ `_row_id` を足す。CSV ごとにビュー(大きなファイルは新しい 5,000 行)と行数の KPI を作り、数値の列があれば折れ線グラフも作る。ホームに並べるグラフは最初の 6 つ(`dashboard.views` で変更可)
  - 文字コードはファイルごとに判別する(UTF-8・BOM 付き UTF-8・cp932)。日本語の見出しも可
  - データは一時ファイルの SQLite に入れ、終了時(Ctrl+C・SIGTERM・端末を閉じる)に削除。オプション: `--db FILE`(残す)・`--append`(追記行だけ取り込む)・`--no-watch`・`--write-config FILE`(推論した設定を config.py に書き出す。上書きしない)・`--open`・`--host` / `--port`
  - 取り込めない名前(引用符・`/`・`,`・`: # ? %` を含む等)・Excel のロックファイル(`~$*.csv`)・隠しファイル・タブ / セミコロン区切りのファイルは理由を示して飛ばす
- **`monitor-app startproject NAME --from-csv DIR`** — 手元の CSV から推論した config.py と CSV のコピーでプロジェクトを作る(サンプルの CSV は入れない)。**`--deploy docker,systemd,windows|all`** で起動ファイルも生成。生成するプロジェクトに `.gitignore`(`instances/*.db*`・`.env`・`logs/`・`backups/` など)を追加
- **`monitor-app deploy [docker|systemd|windows|all] [--project DIR] [--port N] [--config FILE] [--force]`** — 起動ファイルを生成し、次の手順を表示する。既存のファイルは `--force` なしでは上書きしない。対象を省略すると Docker とこの OS 向けのもの
  - どの対象でも、プロジェクトの `.env` に `MONITOR_API_KEY` が無ければ推測されにくいキー(URL で使える 32 文字)を生成して書く(`startproject --deploy` も同じ)。キーそのものは表示せず、書いた場所を表示する。新しく作る `.env` は所有者だけが読める(0600。`sudo` で実行したら `sudo` したユーザーの所有)。既にあるキーは変えず、説明用の値なら警告する。`startproject`(`--deploy` なし)・`runserver`・`serve` は従来どおりキーなしで手元で動く
  - `--config FILE` — systemd のユニット・`start-monitor.bat`・compose の `command:` で runserver に渡す設定ファイル(プロジェクトのフォルダからの相対パスか絶対パス。Docker は相対パスのみ)
  - systemd・windows は、フォルダに `config.py`(または `--config` のファイル)が無ければ終了コード 1 で止まる(`--force` で生成する)。docker は警告だけ(空のフォルダにはサンプルを書く)
  - docker: 公開イメージを使い、フォルダをマウントする `compose.yaml` と `.dockerignore`(`.env` の `MONITOR_PORT`・`TZ`・`MONITOR_IMAGE`・`MONITOR_IMAGE_TAG` を使う。自分でビルドしたイメージは `MONITOR_IMAGE=monitor-app`)。`cap_drop: [ALL]`・`cap_add: [SETUID, SETGID, CHOWN]`・`no-new-privileges` で権限を絞り、ヘルスチェックは `python -I` で動かす
  - systemd: 今の Python で `runserver --import-csv-if-empty` を動かす `monitor-app.service`(異常終了時に再起動、停止は 15 秒以内、今のユーザーで実行)
  - windows: ダブルクリックで起動する `start-monitor.bat`(ログは `logs\monitor.log`)と、タスク スケジューラに登録する `install-task.ps1`(PC の起動時に登録したユーザーで動かす。S4U でパスワードを保存せず、管理者の権限も使わない / `-AtLogon` / `-Uninstall` / `-AsSystem` で SYSTEM。プロジェクトのフォルダ・`config.py`・`start-monitor.bat` をすべてのユーザーが変更できるときは警告する)
  - `start-monitor.bat` と systemd のユニットは `PYTHONSAFEPATH=1` を設定する(プロジェクトのフォルダに置かれたモジュールを読み込まない)
- **`monitor-app check` の強化** — `--data`(CSV の見出し・型・文字コードも点検)、`--strict`(警告でも終了コード 1。CI 向け)、`--fix-schema`(足りない列を追加)を追加。次も報告する:
  - config.py のキーの綴りの誤り(行番号と正しい候補つき)、SQL の誤り(全ビュー・KPI を空の DB で試行)、存在しないアラート・グラフ・色分け・ラベルの列
  - `.env` と環境変数の `MONITOR_*` の綴りの誤り(`MONITOR_API_KEY`・`MONITOR_PROTECT_READS` の誤りは認証が無効のままになるためエラー)、API キーなしの LAN 公開、届かない通知先
  - config.py と既存の DB の表の違い(DB は読み取り専用で開き、作成も変更もしない)。PostgreSQL の遅れた連番(`schema-sequence-behind`)と、1 秒未満を保てない MySQL の DATETIME の列(`schema-datetime-precision`。`ALTER TABLE t MODIFY ts DATETIME(6)` を示す)も情報として知らせる
  - `--data` は `import-csv` と同じコードで CSV を読み、取り込みと同じ結果を報告する: 見出しの表記ゆれ(BOM・前後の空白。`csv-header-variant`、見えない文字は `\ufeff` のように表示)、変換できない値(取り込みが読み飛ばす行)、CSV の中の主キーの重複(`csv-duplicate-key`。エラー)、読めないバイト(`csv-undecodable`)・CSV として解析できない行(`csv-unparsable`)、`MONITOR_DATABASE_URL` が PostgreSQL / MySQL なら、その DB が受け付けない値(`csv-db-limit`。DB には接続せず、新しく作る表の型で判定)。数値の列の助言は `serve` の推論・取り込みと同じ規則(`007` や 2^53 を超える数は文字列のまま、`1.`・`1e3` は小数)
  - API キーが説明用の値(`change-me`・`secret`・`<...>` など。`api-key-placeholder`)・16 文字未満(`api-key-short`)・ASCII 以外(`api-key-non-ascii`)。主キーを持たないレコードを毎回入れ直す `sources`(`source-reinsert`。`mode="replace"` を案内)
  - 出力は エラー / 警告 / 情報 に分けてヒントを添える。従来の `✅ OK — テーブル N 件 / ビュー M 件` の行はそのまま
- **`monitor-app migrate [--dry-run]`** — config.py に足した列を既存の表に追加する(NULL を許す列の追加のみ。実行する SQL を先に表示)。型の違い・主キーの違い(v0.x の表)・MySQL の単精度 FLOAT など自動で直せないものは、直し方(正確な `ALTER` 文)を表示する。主キーの無い v0.x の表には、作り直す手順(バックアップ → `ALTER TABLE … RENAME TO …_v0` → 起動か `import-csv` で表を作る → `INSERT … SELECT` → `DROP TABLE …_v0`)を実際の列名で示す。PostgreSQL の遅れた連番も直す(「Fixed」を参照)
- **`monitor-app backup [--dest DIR] [--keep N]`** — SQLite の一貫したバックアップを 1 ファイル(`<DB 名>-YYYYmmdd-HHMMSS.db`、所有者だけが読める)に作る。サーバーの稼働中でもよく、WAL にしかない書き込みも含む。古いものは `--keep` 世代(既定 `MONITOR_BACKUP_KEEP`)だけ残す
- **`monitor-app restore FILE --yes`** — バックアップから復元する。`--yes` なしでは置き換わる内容を表示して止まる。先にバックアップを SQLite の `quick_check` で点検し、壊れていれば「バックアップファイルが壊れているため、復元に使えません」と別の世代を案内して今の DB を残す(ファイル全体を読む)。復元の前に今の DB をバックアップのフォルダへ退避する。開けなくなった DB も復旧でき、壊れたファイルは `<DB 名>-damaged-日時.db` として残す
- **`import-csv --if-empty` / `--force`、`runserver --import-csv-if-empty` / `--force`** — 行の無いテーブルにだけ取り込む / 見出しに列が無くても置き換える。取り込みの前に、どの CSV をどのテーブルへ入れるか・一致した列・見出しの表記ゆれ・足りない列を表示する
- **`--config` にプロジェクトのフォルダを指定可能**(`~` も展開)。ほかのフォルダから実行したとき、そのプロジェクトの `.env` も読む(作業フォルダの `.env` と環境変数が優先)。同じ規則を `MONITOR_CONFIG_PATH`(`uvicorn monitor_app.main:app_factory --factory`)と `load_config()` にも適用した
- **`monitor-app --version` / `-V`、`monitor-app --debug`(`MONITOR_DEBUG=1`)**、**`python -m monitor_app`**。`monitor_app.__version__` がインストールされた版を返す(2.3.1 は "2.1.0" を返していた)
- **宣言的設定**
  - 列の型 **`"datetime"`**(SQL の DateTime。時刻順の並べ替え・期間の絞り込みが正しく動く)。SQLite には `YYYY-MM-DD HH:MM:SS`(1 秒未満があるときだけ `.ffffff` を付ける)で保存するため、ビュー・表・グラフのラベル・CSV のエクスポートに `.000000` が付かず、文字列の順が時刻の順になる(生の SQL の `ORDER BY ts`・`WHERE ts >= '…'` が動く)。MySQL / MariaDB の新しい表は `DATETIME(6)`(1 秒未満を丸めない)、PostgreSQL は `timestamp`。読み取りは寛容で、2.3 の文字列の列を `datetime` に変えたときの `2026/10/21 8:00` などの値も日時として読み、読めない値はそのまま返す(500 にしない)
  - **`TableDef(retention=Retention(keep_days=..., keep_rows=..., column=...))`** — 古い行を `MONITOR_RETENTION_INTERVAL_MINUTES`(既定 10 分)ごとに、小分けにして削除する。文字列の列では行ごとにその行の形(`T` 区切り・空白区切り・日付だけ)で比べるため、形が混ざっても新しい行を消さない。空の値と ISO 形式でない値は消さない
  - **`ViewDef(max_rows=N)`** — ビューが返す行数の上限。上限なしのビューが 50,000 行を超えると 1 回警告する
  - `Retention`・`DashboardConfig`・`SourceDef` を `monitor_app` から直接 import できる
- **REST API**
  - **`POST /api/ingest/{table}?on_conflict=error|ignore|update`** — `ignore` は既存の主キーを読み飛ばし(PLC・MES の再送が安全)、`{"success":true,"inserted":n,"skipped":m}` を返す。`update` は上書き(送っていない列は残す)。`error`(既定)は重複で 409
  - **`GET /api/views/{view}/export?bom=1`** — UTF-8 の BOM を付ける(Excel で日本語が化けない)。画面のエクスポートのリンクは BOM 付き
  - **`GET /api/views/{view}/export?raw=1`** — 保存した値をそのまま書き出す(既定では数式として実行されないようにする。Security を参照)
  - **`GET /api/views/{view}` と `/api/views/batch` の `ETag` と `304 Not Modified`**
  - **`/api/health`** の本文に `version`・`database`・`tasks`(バックグラウンド処理ごとの `running`・`last_tick`・`last_error`)を追加。DB に接続できなければ 503。`HEAD` にも応答
- **Docker** — 動くコンテナイメージを `ghcr.io/mikawa-bushi/monitor-app` に公開(linux/amd64・linux/arm64。タグ `X.Y.Z`・`X.Y`・`X`・`latest`)
  - 何もマウントしなければデモ、空のフォルダならサンプルを書き込み、プロジェクトのフォルダをマウントすればそれを動かす。コンテナはフォルダの所有者のユーザーに切り替えて動く
  - ヘルスチェック(`--port` にも追従。プロキシの環境変数を無視し、nobody で動く)、`docker stop` は約 1 秒、`docker run IMAGE check` のようにほかのコマンドも実行できる。`docker run IMAGE --version`(`-V`)は版を表示し、`--help` はマウントしたフォルダにデモを書かずに runserver のヘルプを表示する。書き込めない保存先などは 3 行で原因と直し方を示す
  - 権限を絞った実行(`--cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add CHOWN --security-opt no-new-privileges`)に対応。`SETUID` / `SETGID` が無くてフォルダの所有者に切り替えられないときは、足りない権限を示して止まる
  - チェックアウトからデモを動かす `compose.yaml`、ビルドは `docker build -t monitor-app .`
- **リバースプロキシ** — `MONITOR_ROOT_PATH=/monitor` でサブパス配信(プレフィックスを外すプロキシでも外さないプロキシでも動く。nginx・Caddy で確認)。ページ・静的ファイル・API・ログインのリダイレクト・Cookie がサブパスの中に収まる。`MONITOR_FORWARDED_ALLOW_IPS` で `X-Forwarded-*` を信頼するプロキシを指定
- **新しい実行時設定** — `MONITOR_SQLITE_JOURNAL_MODE`・`MONITOR_SQLITE_SYNCHRONOUS`・`MONITOR_SQLITE_BUSY_TIMEOUT_MS`・`MONITOR_DB_WAIT_TIMEOUT`・`MONITOR_CSV_ENCODING_FALLBACK`・`MONITOR_VIEW_CACHE_MAX_AGE_MS`・`MONITOR_BACKUP_DIR`・`MONITOR_BACKUP_INTERVAL_HOURS`・`MONITOR_BACKUP_KEEP`・`MONITOR_RETENTION_INTERVAL_MINUTES`・`MONITOR_ROOT_PATH`・`MONITOR_FORWARDED_ALLOW_IPS`・`MONITOR_COMPRESS_RESPONSES`・`MONITOR_ACCESS_LOG`・`MONITOR_LOG_FORMAT`(`json` で 1 行 1 つの JSON)・`MONITOR_SMTP_SECURITY`(`starttls` / `ssl` / `none`)・`MONITOR_NOTIFY_RETRIES`・`MONITOR_SMTP_TLS_VERIFY`(SMTP の証明書の検証。既定 `true`)・`MONITOR_ALLOWED_HOSTS`(受け付けるホスト名)・`MONITOR_API_DOCS`(API ドキュメントを出すか。既定 `true`)・`MONITOR_VIEW_CACHE_MAX_MB`(ビューのキャッシュのメモリの上限。既定 256。`0` で上限なし)。一覧は README の「実行時設定」と `.env.example`
- **定期バックアップ** — `MONITOR_BACKUP_DIR` を設定すると、稼働中でも安全な方法で `MONITOR_BACKUP_INTERVAL_HOURS`(既定 24 時間)ごとにバックアップする。期限を過ぎていれば起動時にすぐ取る(夜に電源を切る PC でも取れる)。SQLite のみ
  - 複数のプロジェクトで 1 つのフォルダを共有できる。各 DB はファイルの先頭に乱数の ID を 1 回だけ書き(`PRAGMA application_id`。データは変えない)、世代の整理(`MONITOR_BACKUP_KEEP`)・「最後のバックアップ」・`monitor-app backup` の件数は自分のバックアップだけを数える(以前のバックアップも数える)。ほかの DB のバックアップがあれば 1 回警告する。`cp` で複製した DB は同じ ID になる
  - 時計が狂って未来の日時になったバックアップがあっても定期バックアップは止まらない(夏時間のため 1 時間は許す。そのファイルを 1 回警告する)
  - 止められたバックアップ・復元が残した一時ファイル(`.<DB 名>-XXXXXXXX.tmp` と `-journal`)は、1 時間たてば起動時とバックアップのたびに消す
- **通知** — Webhook / メールの送信に失敗したら 1・2・4…秒(最大 30 秒)待って再試行する(`MONITOR_NOTIFY_RETRIES`、既定 2 回)。停止時は送信待ちの通知を送ってから終了する(最大約 5 秒)。起動時に、未知の通知先・接続情報の足りない通知先を警告する。通知は状態が変わった順(発生 → 復帰)に必ず届く
- **2.3.x に戻すための関数** — `monitor_app.db.ingest_state.unwrap_typed_cursors(URL)` が `sources` の読み取り位置を 2.3.x の読める形に戻す(手順は「Upgrade notes」)
- **Python API の範囲を README に明記** — 互換性を守る名前(`monitor_app.__all__`・`create_app`・`app_factory`・`load_config`・`AppSettings`・`integrations`)と、それ以外は内部用であること
- **起動時の表示** — 版・URL・DB(パスワードは伏せる)を 1 行で表示。`0.0.0.0` などで公開し `MONITOR_API_KEY` が無いときは目立つ警告と、ほかの PC から開く URL を表示する。config.py と既存の DB の表の違いは、直し方つきで 1 件ずつ警告する(起動は止めない)
- **アクセシビリティ** — アラートのバナーをスクリーンリーダーが読み上げる(重大は割り込み)。ナビゲーションに名前を付け、モバイルのメニューは Esc で閉じる

### Changed
- **Python 3.11 以上が必要**(従来は 3.10 以上) — Python 3.10 は 2026-10 にサポートが終わった。starlette 1.8 以降・SQLAlchemy 2.1・pydantic-settings 2.16・websockets 17 や、filelock の脆弱性の修正版は 3.11 以上にしか無く、3.10 では脆弱性の修正が届かなくなる。生成する起動ファイルの `PYTHONSAFEPATH=1` も 3.11 以上で効く
- **SQLite を WAL モード・`synchronous=normal`・`busy_timeout=5000` で使う** — 読み書きが互いを待たず、書き込みのたびの fsync も大幅に減る。DB の隣に `-wal`・`-shm` ができる。稼働中に `database.db` だけをコピーすると最新の行が欠けるため、`monitor-app backup` を使う。ネットワーク共有(UNC・ネットワークドライブ・NFS/SMB・WSL の `/mnt/c`・Docker Desktop の共有フォルダ)では自動で `delete`。従来に戻すには `MONITOR_SQLITE_JOURNAL_MODE=delete`
- **CSV の文字コードの既定を `auto` に**(`MONITOR_CSV_ENCODING`。旧既定は `utf-8-sig`) — UTF-8(BOM の有無を問わない)で読めなければ `MONITOR_CSV_ENCODING_FALLBACK`(既定 cp932)で読み、どの文字コードを使ったかを警告する。どれでも読めなければファイル名と設定名を示す短いエラー。UTF-8 のファイルに壊れたバイトが少しあっても、ファイル全体(追記の監視では以後のすべての行)を cp932 で読み直さず、その行だけを行番号つきの警告(「m.csv 29001行目: 文字コード UTF-8 として読めないバイトを含むため、この行は取り込みません」)で読み飛ばす。文字コードを決めた設定(`MONITOR_CSV_ENCODING=cp932` など)でも 1 行だけなら読み飛ばすが、ほとんど読めないファイルは従来どおりエラー(追記の監視はその位置で止まり、行を捨てない)。**移行**: 西欧の Windows の CSV(cp1252)は失敗せずに文字化けして取り込まれるため、`MONITOR_CSV_ENCODING=cp1252` を設定する
- **置き換えの取り込みが、宣言した列の無い CSV を拒否する** — 主キー以外の列が CSV の見出しに無いと、そのテーブルは置き換えずに既存の行を残す(従来はその列を NULL で置き換えていた)。`import-csv` は終了コード 1、`runserver --import-csv` は警告して起動する。**移行**: 意図どおりなら `--force`
- **見出しの表記ゆれを吸収** — 大文字・小文字、全角文字、前後の空白、BOM の違いを宣言した列に合わせて取り込む(従来は黙って捨てていた)。どのテーブルにも合わない CSV は一覧にする
- **取り込みは 1 つのトランザクション** — 失敗すると何も変わらない(従来は途中のテーブルまで確定していた)。外部キーの順に処理する(子を先に削除し、親を先に挿入)。PostgreSQL / MySQL の置き換え・`--if-empty` の取り込みでは、自分自身を参照する表で子が親より前にある CSV も取り込める
- **SQLite の置き換えの取り込みが DB をロックするのは入れ替えの間だけ** — `import-csv`・置き換えモードの監視・`runserver --import-csv` は、先に CSV を一時的な表に読み込み、最後の削除と挿入の間だけ書き込みのロックを持つ。大きな取り込みの間もフォーム・画面・API の書き込みが待ちの上限で失敗しない。取り込み全体の時間は数 % 延びることがあり、表のデータと同じくらいの一時的な容量(SQLite の一時フォルダ)を使う。一時的な表を作れなければ従来の方法で取り込む
- **取り込みの問題をファイルと行で知らせる**
  - CSV の中の主キーの重複は、ファイル・両方の行・キーを示して取り消す(「users.csv 3行目: 主キー id=1 が 2行目と重複しています。取り込みは取り消しました(データは変わっていません)」)
  - PostgreSQL / MySQL で列に入らない値(255 文字を超える文字列、列の範囲を超える整数)は、その行だけを警告して読み飛ばす(「lim.csv 3行目: 列 note の値 '…' が長すぎます(300 文字。PostgreSQL のこの列は 255 文字まで)」)。従来は 1 つの値で取り込み全体が失敗した。`import-csv`・フォルダの監視・`sources` に適用。DB が拒否したそのほかの値は、ファイルと行の範囲を示し、何も変えなかったことを伝える
  - NUL(SD カード・FAT での停電で残る)は解析の前に取り除く。CSV として解析できない行(131072 文字を超える項目など)は、監視を止めたりトレースバックを出したりせず、警告して読み飛ばす。見出しを解析できないときは短いエラー(「<ファイル> の見出し(1 行目)を CSV として読めません」、コード `CSV_FORMAT_ERROR`)。警告に含める長い値は切り詰める
- **`import-csv` の表示** — 取り込みの注意は 1 回だけ(結果の一覧に出し、ログには重ねて出さない)。テーブルごとの行は「users: 0 行 (skip 0、既存 5 行)」。`--keep` の既存のキーの注意に ⚠️ を付けない。見出しの見えない文字は `\ufeff` のように表示する。`serve` も取り込みの注意を要約に 1 回だけ表示する
- **小数の列の `NaN`・`inf`・`-inf`・`Infinity`(JSON の NaN / Infinity も)は空(NULL)として保存する**(どの DB でも `AVG`・`MAX` が正しくなり、MySQL で取り込み全体が失敗しない)。プロセスごとに 1 回、ロガー `monitor_app.coercion` に INFO を出す
- **`--keep`(追記)は主キーが既にある行を読み飛ばして件数を報告する**(従来は IntegrityError で失敗)。主キーの列が無い CSV は毎回追記される。画面で削除した行も CSV に残っていれば入れ直す
- **値がすべて空の行(Excel の `,,,` の行)は読み飛ばす**(従来は空の行として登録)
- **入力フォームのあるテーブルを CSV で置き換えると警告する** — `runserver --import-csv-if-empty` か `import-csv --keep` を案内する。Docker イメージの起動コマンドは `runserver --import-csv-if-empty`(従来は `--import-csv` で、起動のたびに入力が消えていた)
- **日付・日時の受け付ける形式を拡大** — `2026/10/21`・`2026/1/5`・`2026/10/21 8:00`、ISO 8601 の `T`/空白区切り・秒の省略・小数秒・`Z`/`+09:00`。タイムゾーンつきの値は PC のローカル時刻に変換して保存する。REST API とフォームの入力にも適用
- **アラートはビューの全データでだけ評価する** — `?limit=` のページ取得では評価しない(同じ通知の繰り返しを防ぐ)。同じデータは 1 回だけ評価し、アラートだけが変わったときも SSE で送る
- **ビューのキャッシュ** — 同じビューへの同時の要求は 1 回の計算を共有する。ファイルの SQLite では `PRAGMA data_version` で変更を検知し、変わらない結果を `MONITOR_VIEW_CACHE_MAX_AGE_MS`(既定 15 秒)まで使う(ほかのプロセスの書き込みもすぐ反映)。時刻に依存する SQL(`now`・`CURRENT_TIMESTAMP`・`random()` など)と PostgreSQL / MySQL は従来どおり `MONITOR_VIEW_CACHE_TTL_MS`。KPI も同じキャッシュを使う
- **`/api/views/batch` と SSE の JSON を `GET /api/views/{view}` と同じにした** — PostgreSQL / MySQL の DECIMAL は文字列(`"10.500"`)、INTERVAL は ISO 8601、日時は `T` 区切り。NaN と Infinity は `null`(従来は 500)。**移行**: `/api/views/batch` の DECIMAL を数値として扱っていたクライアントは変換する
- **レスポンスの gzip 圧縮を既定で有効に**(1 KiB 以上。SSE は圧縮しない。`MONITOR_COMPRESS_RESPONSES=false` で無効)
- **静的ファイルの URL に版と内容のハッシュを付け、1 年キャッシュする** — 更新後は自動で新しい JS / CSS を読む。HTML の URL はホスト名を含まない形になった
- **画面の更新** — 前の要求が終わってから次を送り、失敗したら最大 30 秒まで間隔を延ばす。応答の無い要求は 60 秒で打ち切る。データが変わらなければ描き直さない。5 秒以上隠れたタブは SSE を止め(通知は続く)、表示されたら最新のデータで再開する
- **ダークテーマの文字色** — 表・フォーム・ログイン・ボタン・リンクのコントラストを WCAG AA(4.5:1 以上)にした。`bg-*` だけを指定したセルには読みやすい文字色を自動で付ける
- **DB のエラーを JSON で返す** — CRUD と取り込みの API で、主キーの重複・参照中の行は 409 `CONFLICT`、長すぎる値・範囲外は 422 `INVALID_PAYLOAD`、DB のロックの待ちの上限は 503 `DATABASE_BUSY`(`Retry-After: 2`。ログはトレースバックなしの WARNING)、表定義の不一致は 500 `DB_SCHEMA_MISMATCH`、その他は 500 `DATABASE_ERROR`(詳細はサーバーのログ、応答には `ref=`)。そのほかの処理されなかった例外も、text/plain ではなくセキュリティヘッダつきの JSON(500 `INTERNAL_ERROR`、`ref=` つき)で返す。従来は text/plain の 500 だった。SQL や送られた値は応答に含めない
- **`GET /api/tables/{table}?limit=&offset=` のページは主キーの順**(行を編集してもページがずれない)。limit なしの一覧の順は変えない
- **CLI のエラーは最大 3 行の短いメッセージを stderr に出す**(`--debug` / `MONITOR_DEBUG=1` でトレースバック)。設定の値の誤り(`MONITOR_PORT=abc` など)、範囲外のポート、不正な `MONITOR_LOG_LEVEL`、使用中のポート、DB の URL の誤り(`postgres://`、`mysql://`、パスワードの `@` など)も短く説明する。`--help` はコマンドを使う順に並べ、すべて日本語で説明する
- **`runserver`** — 取り込みの前に config.py を検証し、ポートが空いているかを確かめる。ワーカーは常に 1 プロセス。uvicorn のログにも時刻が付き、アクセスログは stderr に出る(従来は stdout)。`--reload` で `--config` のフォルダの config.py も監視する。権限の無いポート(1024 未満、Windows の Hyper-V の予約)・名前を引けないホスト・この PC のものでないアドレスは、uvicorn のエラー(終了コード 3)ではなく、取り込みの前にヒントつきで終了コード 1 にする(`serve` も同じ)
- **`--config <別のフォルダ>` で空の DB を作らない** — 相対パスの DB(取り込むときは CSV のフォルダも)が作業フォルダに無く config.py のフォルダにだけあるとき、空の DB を作って動かずに、`cd <プロジェクトのフォルダ>` か絶対パスの `MONITOR_DATABASE_URL` / `MONITOR_CSV_DIR` を案内して終了コード 1 で止まる(`check` は警告、`sync-sources` は CSV のフォルダについて警告だけ)。相対パスは従来どおり作業フォルダが基準。0.1.x の `config/config.py` の構成に出ていた誤った警告は出なくなった
- **CLI のエラーの案内** — SQLite の権限のエラーは書き込めないファイル・フォルダを名指しし、所有者と Docker のマウントの直し方を示す(SQLite にホスト・パスワードの案内を出さない)。WAL への切り替えの警告は「ほかのプロセスが使用中」と「読み取り専用」を区別する。`postgres://` の URL の案内は、psycopg が無ければ同梱の pg8000 を勧める
- **未知の `MONITOR_*` の点検** — 接頭辞 `MONITOR_` を除いた名前で候補を探し、`MONITOR_DB_URL`・`MONITOR_DB`・`MONITOR_DATABASE` には `MONITOR_DATABASE_URL` を勧める。`MONITOR_NAME`・`MONITOR_URL` のような無関係な変数に的外れな候補を出さず、認証のエラーにもしない(警告。終了コード 0)。文言は「環境変数の MONITOR_X は monitor-app の設定ではありません」
- **PostgreSQL / MySQL に接続できるまで起動時に待つ**(`MONITOR_DB_WAIT_TIMEOUT`、既定 15 秒。パスワード違いなどはすぐ失敗する)。`import-csv`・`sync-sources` も同じ。待っている間も Ctrl+C・`docker stop`・`systemctl stop` ですぐ止まる。1 回の接続は、URL で指定しない限り 10 秒で諦める(応答しないホストでも `MONITOR_DB_WAIT_TIMEOUT` を守る。長いクエリには影響しない)。`check` は表定義の読み取りを 3 秒で諦める(従来は約 21 秒)
- **停止が速く安全に** — `docker stop`・`systemctl stop`・Ctrl+C で、実行中のバックグラウンドの処理(フォルダの監視の取り込み・保持期間による削除・アラートの評価・`sources`)を次の SQL の実行時に打ち切り、トランザクションを取り消す。待つのはタスクごとに最大 3 秒(全体で 4.5 秒)で、それを過ぎたら待たずに終了する。ログに「<タスク>: 停止の指示を受けて処理を打ち切りました」(INFO)・「<タスク>: 実行中の処理が 3 秒以内に終わらないため、待たずに停止します」(WARNING)を出す。SSE の接続も停止時にきれいに閉じる(画面ごとの「ASGI callable returned without completing response」のエラーが出なくなった)
- **1 回きりのコマンドも SIGTERM で止まる** — `import-csv`・`check`・`migrate`・`sync-sources`・`startproject`・`deploy` は、Docker の PID 1 でも DB の起動待ちの間でも SIGTERM で止まり、「停止の指示(SIGTERM)を受けたため、<コマンド> を中止しました」を表示して終了コード 143 で終わる
- **多くの閲覧者でも API が遅くならない** — SSE は専用の 8 つのスレッドを使い、計算中のビューを待つ閲覧者はスレッドを持たない。`/api/health` も専用のスレッドで答える(Docker のヘルスチェックが誤って unhealthy にならない)。SQLite で、小さな読み取りが続いても大きな表の読み取りが止まらない
- **ビューのキャッシュのメモリに上限** — `MONITOR_VIEW_CACHE_MAX_MB`(既定 256)を超えたら、最近使っていない結果から捨てる。上限の 1/16 を超えるページ(`?limit=`)の結果はキャッシュしない。期限の切れた結果は新しい結果を入れなくても捨てる。ビューの表示・SSE・KPI の応答は `Cache-Control: private, no-cache`(共有のプロキシに保存させない)
- **新しく作る表** — 小数の列は倍精度(DOUBLE)、`_ingest_state` の列は VARCHAR(255)。PostgreSQL / MySQL では主キー・外部キー・その参照先以外の整数の列を `BIGINT` にする(Unix 時刻のミリ秒も入る。主キー・外部キーは INTEGER のまま)。既存の表は起動時に変更しない(以前の INTEGER の列に入らない値の行は警告して読み飛ばす)。MySQL のセッションは `NO_AUTO_VALUE_ON_ZERO`(明示した id 0 を保つ)
- **`sources`** — 取り込んだ行とカーソルを同じトランザクションで保存する。ウォーターマークのカーソルは型を保った JSON(`{"v":11}`)で保存する(2.3 以前の文字列のカーソルも読める)。ウォーターマークが NULL の行と、JSON のオブジェクトでないレコードは警告して読み飛ばす。カーソルは書き込みのトランザクションの中で読み直すため、cron の `sync-sources` とフォルダの監視が同じソースを同時に読んでも行が二重にならない。`kind="json"` のソース(と、`query` があり `watermark_column` の無い sqlite のソース)は既定の追記モードで、主キーが既にあるレコードを読み飛ばして新しいものだけを足す。`sync-sources` は実際に追加した行数を表示する
- **追記モードの監視**(`MONITOR_INGEST_MODE=append`)は、ファイルの続きのバイトだけを読む。書きかけの最後の行は完成してから取り込む。ファイルがローテート・書き直しされたら先頭から読み直す(主キーが既にある行は読み飛ばす)
  - 読み取り位置を DB(`_ingest_state` の `csv:<テーブル>`)に、取り込んだ行と同じトランザクションで保存する。サーバーを止めている間に追記された行も次の起動で取り込む(Docker・systemd の既定の `runserver --import-csv-if-empty` を含む。2.3 は止めていた間の追記をすべて取りこぼしていた)。止めている間に差し替え・短縮されたファイルは先頭から読み直す。`import-csv`・`--keep`・`--import-csv` は、書き込んだテーブルの読み取り位置を消す
- **フォルダの監視は失敗した CSV を取り込み直す** — 「database is locked」などで失敗したファイルは、次の確認で、その後は間隔を倍にしながら(最大 60 秒)、ファイルが変わればすぐに取り込み直す。成功するまで `/api/health` がエラーを示す。直らないファイルは取り込み直すたびに 1 回警告する(「(N 回目。…秒後以降にもう一度取り込みます)」)
- **置き換えモードの監視** は、同じ回に変わった CSV をまとめて 1 トランザクションで置き換える(関連する CSV を揃えて差し替えても外部キーに違反しない)
- **config.py の未知のキーを警告する**(ConfigWarning。行番号と候補つき)。読み込みは続ける。`python -W error` ではエラー。config.py の誤りは、モデル名・行番号つきの日本語で説明する。ビューと KPI の SQL の末尾の `;` を許す(従来はページ送りが壊れた)
- **`sqlite:///~/…` の `~` をホームフォルダとして展開する**。SQLite の DB のフォルダ(`instances/` など)は無ければ作る
- **メール** — `MONITOR_SMTP_SECURITY=ssl` / `none` で `MONITOR_SMTP_PORT` を省略すると 465 / 25 を使う(既定の `starttls` は従来どおり 587)
- **雛形(startproject)** — config.py は列の型を明示し、`datetime`・`Retention`・`max_rows` の例をコメントで示す。`orders_summary` は新しい 500 件を表示する。`.env.example` はすべての `MONITOR_*` を説明する
- **依存パッケージの下限** — SQLAlchemy 2.0.8(未満は PostgreSQL で 256 文字以上の文字列を 255 文字に切り詰める)、sse-starlette 3.3(未満はリアルタイム更新や停止が不安定。3.3 から停止時に SSE をきれいに閉じられる)、jinja2 3.1.6(未満に既知の脆弱性)、PyMySQL 1.2(未満は MySQL 8 の再起動後に cryptography なしで接続できない)、uvicorn 0.47(SSE の接続中でも SIGTERM で止まる)、typer 0.26(click の固定が不要。`click<8.2` の制約を外した)。extra **`[postgres]`**(psycopg。高速な PostgreSQL ドライバ)を追加
- **開発・CI** — Poetry から uv + hatchling に移行(`uv sync --all-extras`、`uv.lock`)。CI は Python 3.11〜3.14(Linux)・Windows・macOS、最低バージョンの依存、PostgreSQL 16 / MySQL 8.4、wheel と Docker イメージのスモークテストを実行する。リリースは `v*` タグからだけ行い、全テストに通った版を PyPI と GHCR に公開する。GitHub Actions はコミットの SHA で固定し(版はコメント)、チェックアウトは認証情報を残さない。Dependabot(`.github/dependabot.yml`)が actions と Python の依存(`uv.lock`)の更新を週 1 回、公開から 7 日後に提案する(脆弱性の修正は待たずに届く)。`dependency-audit.yml` が `uv.lock` の依存を pip-audit で調べる(PR ごと・週 1 回)。sdist に `docker/entrypoint.sh`・`docker/healthcheck.py` を含め、sdist からテストを実行できる。テストは開発者のシェルの `MONITOR_*`(`MONITOR_TEST_*` は除く)とリポジトリ直下の `.env` を無視し、各テストを空の一時フォルダで実行する。ruff で関数の複雑さ(C901、上限 20)を検査する

### Fixed
- **PostgreSQL / MySQL で使えない問題を修正**
  - `import-csv` と `runserver --import-csv` の 2 回目以降が外部キーで失敗した
  - CSV の id を取り込んだあと、画面・API での追加が主キーの重複で失敗した(PostgreSQL の連番を進めるようにした。連番は戻さない)。2.3.x で入れた DB で遅れたままの連番も、最初の `runserver` / `serve` / `import-csv` / `sync-sources` / 監視の起動と `migrate` で 1 回だけ進める(「テーブル 'users' の連番を表の最大値に合わせました(0 → 5)」)。遅れていない連番には触れないため、特別な権限は要らない。進められなければ、管理者が実行する SQL(`SELECT setval(pg_get_serial_sequence('users', 'id'), (SELECT MAX(id) FROM users))`)を警告に示す。稼働中にほかのプロセスが id を指定して追加しても、次のフォーム・API の追加が連番を進めて 1 回だけやり直す(409 にしない)
  - MySQL で、自分自身を参照する外部キーの表(`parent_id` が同じ表を指す)の置き換えの再取り込みが必ず失敗した
  - 256 文字以上の文字列が 500 になった(422 で理由を返す)、MySQL で `sources` が動かなかった、サーバーに切られた接続を使って失敗した、MySQL で明示した id 0 が振り直された
  - 主キーが NULL のレコードが PostgreSQL で NOT NULL 違反になった
- **CSV の取り込み**
  - 見出しの前後に空白がある・大文字小文字が違う列が、黙って NULL で取り込まれた
  - 追記モードの監視が、書きかけの最後の行を途中までで保存した
  - `import-csv --keep` の 2 回目が IntegrityError で失敗した
  - 1 回の取り込みでレコードごとにキーが違うと、最初のレコードに無い列が捨てられた(または 500)
  - `instances/` フォルダが無いと `unable to open database file` で起動できなかった
- **`sources`** — 取り込みの途中で落ちると主キーの重複エラーが毎回続いた。ウォーターマークが NULL の行で毎回失敗・重複した。型の無い SQLite の列で 2 回目以降が取り込まれなかった。JSON のオブジェクトでないレコードで落ちた。`kind="json"` のソースが既定の追記モードで、ファイルが変わった後のポーリングのたびに主キーの重複エラーになった。cron の `sync-sources` と監視が同じソースを読むと行が二重に入ることがあった
- **フォルダの監視** — 取り込む前に CSV を処理済みとして記録していたため、一時的な失敗(DB のロックなど)の後に取り込み直さず、`/api/health` も正常に戻っていた。mtime だけで変更を見ていたため、時刻の刻みが粗いファイルシステム(Windows は約 16 ms、FAT は 2 秒)で続けて書き込むと、次の書き込みまで取り込まれなかった(サイズの変化でも検知する)
- **アラート** — API でページ単位(`?limit=`)に読むと、アラートの発火と復帰が繰り返され、同じ通知が何度も送られた
- **エクスポート** — 日本語など ASCII 以外の名前のビューのエクスポートが 500 になった(RFC 5987 の `filename*` で正しいファイル名を返す)
- **画面**
  - ダークテーマで表・フォームのラベル・ログイン画面の文字がほぼ読めなかった(コントラスト 1.05:1)
  - 応答の返らない要求が 1 つあると、大型表示・ダッシュボードの更新が止まったままになった
  - 大型表示で、切り替えた直後に前のビューのデータが一瞬表示された。進捗バーがデータの更新のたびに最初に戻った
  - 表のタブを 6 つ以上開くと、同じサーバーのほかのページが開けなくなった(隠れたタブは接続を閉じる)
  - `#`・`?`・`%`・空白を含むビュー名のリンクが壊れていた
  - 存在しないビューの SSE が、応答の開始後にエラーになった(404 の JSON を返す)
  - v1 形式の config.py の `FAVICON_PATH='favicon.ico'` が 404 になった(同梱のアイコンを表示)
- **CLI** — 日本語版 Windows で出力をリダイレクトすると `check` などが UnicodeEncodeError で失敗した。設定の値の誤り・範囲外のポート・不正な `MONITOR_LOG_LEVEL` で長いトレースバックになった(`check` を含む)。`runserver` で `MONITOR_LOG_LEVEL=warn` などが動かなかった
- **停止** — 起動時の CSV の取り込み中や DB の起動待ちの間に `docker stop` / `systemctl stop` しても止まらず、強制終了(SIGKILL)されていた(0.2 秒以内に止まり、取り込みは取り消す)。停止時に送信待ちの通知が失われた
- **v0.x の表** — 主キーの無い表へのレコードの追加が、存在しない id を返していた(500 `DB_SCHEMA_MISMATCH` で理由を返し、取り消す)
- **Docker** — 従来の `docker/Dockerfile` は v2 では動かなかった(新しいイメージで解決)

### Performance
数値は開発用の PC(8 コア・Python 3.13・ファイルの SQLite)で v2.3.1 と交互に測った中央値で、環境によって変わる(ほかの処理で CPU が混んでいる間に測ったため、絶対値より比を目安にしてほしい)。DB と CSV のファイルは RAM ディスク(tmpfs)に置いた。「SQLite の書き込み」だけは Docker コンテナから NVMe の実ディスクで測った。
- **CSV の取り込み** — 100 万行(57 MB・8 列): 6.0 秒・最大 584 MB → 4.7 秒・約 60 MB(約 1.3 倍速い)。20 万行: 1.16 秒・159 MB → 0.93 秒・61 MB。cp932 の 20 万行: 1.15 秒 → 0.95 秒(自動判別でも同じ)。メモリは行数によらずほぼ一定。`--keep` で 100 万行すべてが既存: 失敗 → 約 2.8 秒で全件読み飛ばし
- **追記モードの監視**(100 万行の CSV) — 起動 3.2 秒 → 0.1 秒、追記 10 行の取り込み 3.2 秒 → 約 1 ミリ秒、メモリ 557 MB → 67 MB
- **同時アクセス**(20 万行の DB) — 同じ 1 万行のビューへの同時 30 リクエスト: 約 40 秒 → 約 40 ミリ秒(SQL の実行 30 回 → 1 回。従来の時間は CPU の負荷によって 7〜40 秒と大きく変わる)。別々の 1 万行のビュー 30 個: 40 秒 → 0.65 秒。10 万行のビューへの同時 10 リクエスト: 70〜115 秒 → 0.2 秒
- **SSE 30 クライアント**(1 万行のビュー、毎秒 5 行の書き込み) — サーバーの CPU 182 % → 12 %、最初のイベントまで 15 秒 → 0.4 秒、書き込みのタイムアウトなし(従来は 1 件に 30 秒)
- **待機中**(10 万行のビューにアラート 1 件、閲覧者なし) — CPU 15.8 % → 約 1 %
- **API の応答** — キャッシュ済みの 10 万行のビュー(13.6 MB): 72 → 5 ミリ秒。gzip で受け取るブラウザには圧縮済みの 1.7 MB を約 1.5 ミリ秒で返す(圧縮はデータが変わったときに 1 回だけ)。ダッシュボードの `/api/views/batch`: 63 → 1.3 ミリ秒(gzip では約 10 ミリ秒)、キャッシュなしの 10 万行のビュー: 442 → 199 ミリ秒、変化なしの 304: 約 0.8 ミリ秒・0 バイト。表の一覧(20 万行): 812 → 740 ミリ秒
- **表の一覧(`/api/tables/{table}`)の大きな読み取りが重なったとき** — 1 万行の一覧を 8 つ同時に: 8.9 秒 → 0.14 秒。10 万行の一覧を 4〜8 つ読み続けている間、それらの読み取りは約 2 倍進み、その間の小さな要求の中央値は約 30 → 10〜15 ミリ秒(ただし遅い側の 5 %(95 パーセンタイル)は 70〜120 → 180〜220 ミリ秒に延びた。CPU が混んだ状態での測定)
- **SQLite の書き込み**(WAL + normal、NVMe) — 1 件の追加の中央値 1.1 → 0.26 ミリ秒、400 件の書き込みでの fsync 1,608 回 → 6 回
- **転送量** — gzip で `bootstrap.css` 233 KB → 32 KB、2 MB のビューは約 7.7 分の 1(圧縮約 14 ミリ秒)。静的ファイルは再訪問時に要求しない
- **Docker** — イメージ 336 MB(圧縮時 77 MB)、`docker run` から最初の応答まで約 1.2 秒、SSE の接続があっても `docker stop` 約 0.8 秒

### Security
- **秘密情報を表示しない** — DB の URL のパスワード(`@` を含む場合も)と `?password=`・`?pwd=`・`?token=` などのクエリの値を起動ログ・エラーから伏せる。Webhook の URL をログに出さない。設定の値の誤りの説明でも、パスワード・キー・URL の値は表示しない。CLI の例外表示にローカル変数を出さない
- **API キーなしの LAN 公開を警告** — `runserver` / `serve` の起動時と `check`。`MONITOR_API_KEY`・`MONITOR_PROTECT_READS` の綴りの誤り(認証が無効のまま起動する)を `check` がエラーにする
- **DB のエラーの応答に SQL や送られた値を含めない**(詳細はサーバーのログだけ)
- **Cookie** — サブパス配信ではログインの Cookie をサブパスに限定する。`X-Forwarded-*` を信頼するプロキシを `MONITOR_FORWARDED_ALLOW_IPS` で指定でき、そのプロキシを通した HTTPS では Cookie に `Secure` が付く
- **通知** — `MONITOR_SMTP_SECURITY=none` で認証情報を平文で送る設定を警告する
- **バックアップのファイルは所有者だけが読める**(0600)
- **空の `MONITOR_API_KEY`**(`.env` の空の行、未設定の Compose の変数)を「キーなし」として扱う。従来は認証が有効に見えるのに、誰でも作れるセッションの Cookie で書き込めた。キーが無いときの警告もこの場合に出る
- **API キーをバイト列で比べる** — ASCII 以外のキーや `X-API-Key` ヘッダで 500 にならない(誤りは 401)。日本語のキーはブラウザのログインで、また UTF-8 で送るクライアントの `X-API-Key` で使える。`check` と起動時のログは、説明用の値(`change-me`・`secret`・`<...>` など)・16 文字未満・ASCII 以外のキーを警告する
- **ログインの Cookie** — 値は `<発行時刻>.<署名>` になり、サーバーが 12 時間(Cookie の Max-Age と同じ)で拒否する。ログアウトするとサーバー側でも(再起動まで)無効になる
- **SMTP の証明書を検証する**(`starttls`・`ssl`)。新しい設定 `MONITOR_SMTP_TLS_VERIFY`(既定 `true`)。社内の CA はプロセスの環境変数 `SSL_CERT_FILE` で指定する(`.env` の行では効かない)。検証できない自己署名の中継サーバーは `MONITOR_SMTP_TLS_VERIFY=false` にし、`check` と起動時に警告する
- **DNS リバインディング対策** — 新しい設定 `MONITOR_ALLOWED_HOSTS`(カンマ区切り。`*.example.com` でサブドメイン、`*` で確かめない)。既定では、`MONITOR_HOST` がループバックで、`MONITOR_ROOT_PATH` も `MONITOR_FORWARDED_ALLOW_IPS` も設定されておらず、接続がループバックから来たときだけ確かめ、`localhost`・`*.localhost`・待ち受けの名前・この PC のホスト名・IP アドレス以外の Host ヘッダを `400 Invalid host header` で断る(断った名前はログに 1 回、直し方つきで出す)。LAN・Docker(0.0.0.0)・案内しているリバースプロキシの構成は影響を受けない。`runserver --host` の値もアプリに渡す。一覧を書くと、どのアドレスでも確かめる
- **API ドキュメント** — `/docs` と `/redoc` は版を固定した Swagger UI 5.33.1・ReDoc 2.5.4 を Subresource Integrity つきで読み込み、Google Fonts を使わない。`MONITOR_PROTECT_READS=true` ではログインが必要で、`/openapi.json` にもキーかセッションが必要。新しい設定 `MONITOR_API_DOCS`(既定 `true`。`false` で 3 つとも出さない)
- **CSV・xlsx のエクスポートで数式を書き出さない** — `=` `+` `-` `@`・タブ・CR で始まる文字列のセルは、CSV では先頭に `'` を付け、xlsx では文字列として保存する。数値は変えない。`?raw=1` で保存した値そのまま
- **エラーの応答** — 処理されなかった例外の 500 にもセキュリティヘッダを付ける。ビュー・バッチ・KPI の応答は `Cache-Control: private, no-cache`
- **配備用の API キー** — `monitor-app deploy`・`startproject --deploy` が推測されにくいキーを `.env`(0600)に書く(Added を参照)。`.env.example` は `change-me` を勧めず、キーの作り方を示す
- **Windows の起動時のタスク** は SYSTEM ではなく登録したユーザー(S4U)で動き、プロジェクトのフォルダがすべてのユーザーから変更できれば警告する。`start-monitor.bat` と systemd のユニットは `PYTHONSAFEPATH=1`
- **Docker** — コンテナはマウントしたフォルダの所有者のユーザーに切り替え、そのとき Linux の特権(capability)をすべて捨てて `no_new_privs` を設定する。`/project` が root の所有なら uid 0 のまま特権を持たずに動き、rootful Docker では `chown` の直し方を 1 行で警告する。ヘルスチェックは `python -I` で、プロキシの環境変数を無視し、nobody で動く。スクリプトの権限を固定し(0755 / 0644)、setuid / setgid の実行ファイルを残さず、`chown` はシンボリックリンクを辿らない。イメージにはコンパイラ・curl・sqlite3 を入れない
- **GitHub Actions** — actions をコミットの SHA で固定し、チェックアウトは認証情報を残さない(Changed を参照)。リリースの `pypi` 環境には承認者を置き、`v*` タグだけに限ることを推奨する
- **依存の下限** — jinja2 >= 3.1.6(既知の脆弱性を除く)
- **開発用の依存** — `uv.lock` の virtualenv を 21.14.13(GHSA-cx6f-vjhg-g3cc)、filelock を 4.2.4(GHSA-v4x8-3wr5-3wq8 など 6 件)に更新。パッケージの実行時の依存には影響しない

### Removed
- 使われていなかった画像 `img/background.webp`・`img/logo.webp`(wheel が約 478 KB 小さくなった。`favicon_path` にこれらを指定していた場合のみ影響)
- `docker/Dockerfile`・`docker/docker-compose.yml`・`docker/.dockerignore`(v2 では動いていなかった)→ リポジトリ直下の `Dockerfile`・`compose.yaml` と `monitor-app deploy docker`
- 開発用の Poetry の設定と `MANIFEST.in`(uv + hatchling に移行)
- 依存の `click<8.2` の固定(typer 0.26 以降は click を同梱する)

### Upgrade notes
- **Python 3.10 の環境**: 2.4 は Python 3.11 以上が必要で、3.10 の `pipx upgrade` / `pip install -U` は 2.3.1 のまま更新しない。`uv tool install monitor-app`(3.11 以上の Python を自動で取得する)か、3.11 以上の Python で入れ直す(`pipx reinstall --python python3.12 monitor-app`)
- **更新**: `pipx upgrade monitor-app`(または `uv tool upgrade monitor-app` / `pip install -U monitor-app`)。そのあと `monitor-app check --data` で、直すべき点(綴りの誤り・DB の表との違い・CSV の問題)を確かめる(DB は変更しない)
- **起動コマンド**: `runserver --import-csv` を起動のたびに使っていた場合は `runserver --import-csv-if-empty` に変える(画面・フォームから入力した行が消えなくなる)
- **バックアップ**: 初回の起動で SQLite が WAL になる。DB ファイルのコピーによるバックアップは `monitor-app backup` か `MONITOR_BACKUP_DIR` に切り替える
- **文字コード**: cp1252 の CSV を使っている場合は `MONITOR_CSV_ENCODING=cp1252`
- **列を足した config.py**: `monitor-app migrate --dry-run` で SQL を確かめ、`monitor-app migrate`
- **MySQL**: 2.3 以前に作った表の小数の列は単精度(`1234567.89` → `1234570`)。起動時の警告と `migrate` が示す `ALTER TABLE <表> MODIFY <列> DOUBLE;` を実行する
- **ログ**: アクセスログを stdout から読んでいた場合は stderr から読む
- **ログインし直す**: 2.3.x のブラウザのセッションは使えなくなるため、利用者は 1 回ログインし直す
- **空の `MONITOR_API_KEY=`**: 「キーなし」として扱う(従来は回避できる認証だった)。本物のキーを書くか、`monitor-app deploy` で生成する
- **メールの通知**: 自己署名などの正しくない証明書の SMTP の中継サーバーは、環境変数 `SSL_CERT_FILE`(社内の CA)か `MONITOR_SMTP_TLS_VERIFY=false` を設定するまで送れない(失敗のログに両方の設定を示す)
- **同じマシンのリバースプロキシ**: ルートのパスで公開し、元の Host ヘッダのまま 127.0.0.1 で待ち受ける monitor-app へ転送していて、`MONITOR_ROOT_PATH` も `MONITOR_FORWARDED_ALLOW_IPS` も設定していないなら、`MONITOR_ALLOWED_HOSTS=<公開する名前>` を設定する
- **PostgreSQL**: 2.3.x で CSV から入れた DB の遅れた連番は、最初の起動で自動的に直る(作業は不要。権限が無ければ警告の SQL を管理者が実行する)
- **API のクライアント**: `/api/views/batch` の DECIMAL(PostgreSQL / MySQL)は文字列になった。gzip を解凍しない独自のクライアントは `Accept-Encoding` を送らないか、`MONITOR_COMPRESS_RESPONSES=false`。DB のロックは 503 `DATABASE_BUSY`(`Retry-After` の後にやり直す)、処理されなかったエラーは JSON の 500 `INTERNAL_ERROR` になった。エクスポートの値をそのまま使うプログラムは `?raw=1` を付ける
- **Docker**: `docker build -f docker/Dockerfile .` は `docker build -t monitor-app .` に変わった。自分のプロジェクトは `monitor-app deploy docker` で作る `compose.yaml` を使う。コンテナ内で `backup` などを実行するときは `docker compose run --rm monitor-app backup`(`exec` は root で動くため、作ったファイルを root しか読めなくなる)
- **2.3.x に戻す場合**: `"datetime"` 型の列・`retention`・`max_rows` や、`monitor_app` からの `Retention`・`DashboardConfig`・`SourceDef` の import を使った config.py は 2.3.x では読み込めない。WAL のままでも、SQLite のファイルの先頭にバックアップの ID があっても 2.3.x で開ける
  - config.py で `sources` か procdiag・netdiag・network-checker のプリセットを使っている場合だけ、読み取り位置を戻す。2.4 はウォーターマークを型つきの JSON(`{"v": 12}`)で保存し、2.3.x はこれを比べられないため、そのままでは何も取り込まない
  - **`_ingest_state` の行は削除しない**。削除すると 2.3.x が最初から取り込み直し、ポーリングのたびに主キーの重複で失敗するか、行が二重に入る
  - サーバーを止め、2.4 が入っているうちに、プロジェクトのフォルダで次を実行する(PostgreSQL / MySQL は `MONITOR_DATABASE_URL` の値を渡す。pipx・`uv tool` で入れたなら `python` の代わりに `uvx --from monitor-app python`):
    `python -c "from monitor_app.db.ingest_state import unwrap_typed_cursors as u; print(u('sqlite:///instances/database.db'))"`
  - 同じことを SQL で行うなら: SQLite `UPDATE _ingest_state SET cursor = json_extract(cursor, '$.v') WHERE cursor LIKE '{"v":%'`、PostgreSQL `UPDATE _ingest_state SET cursor = (cursor::json ->> 'v') WHERE cursor LIKE '{"v":%';`、MySQL ``UPDATE _ingest_state SET `cursor` = JSON_UNQUOTE(JSON_EXTRACT(`cursor`, '$.v')) WHERE `cursor` LIKE '{"v":%';``
  - そのあと 2.3.x を入れると、止まったところから続けて取り込む。2.4 も戻した形を読めるため、あとで再び更新しても問題ない。`csv:` で始まる行(追記の監視の読み取り位置)は 2.3.x が無視する(消してもよい)
- **既知の制限**
  - `MONITOR_INGEST_MODE=append` で、起動時に全体を取り込んだ直後(`runserver --import-csv`、または `--import-csv-if-empty` の初回の起動)は、監視が始まるまでの数秒間に追記された行を取り込まない(`monitor-app serve --append` にはこの隙間がない)。2.3 から更新した最初の起動は、読み取り位置がまだ無いためファイルの末尾から読み始める
  - フォルダの監視はファイルの更新日時で変更を検知する。FAT / exFAT や SMB では、1 回の確認の間の 2 回の書き込みが 1 回に見え、最後の行が次の書き込みまで待つことがある
  - PostgreSQL / MySQL で、自分自身を参照する表の子が親より前にある CSV は、追記(`--keep`・追記の監視)では取り込めない(置き換え・`--if-empty` では並べ替える)
  - 2.3 で作った PostgreSQL / MySQL の表の整数の列は INTEGER のままで、2^31 を超える値の行は警告して読み飛ばす(`ALTER TABLE` で BIGINT に広げる)。`check --data` の `csv-db-limit` は新しく作る表の型で判定するため、この場合は警告しない
  - `uvicorn monitor_app.main:app_factory` で直接起動したときは、作業フォルダの取り違え(相対パスの DB が `MONITOR_CONFIG_PATH` のフォルダにしか無い)を確かめない(CLI のコマンドは確かめる)
  - ログインと `X-API-Key` の試行の回数は制限しない(推測されにくい長いキーを使う。`monitor-app deploy` が生成する)
  - Docker のデモ(何もマウントしない・空のフォルダ)は API キーなしで動く(コンテナのログに警告が出る)
  - macOS のネットワーク共有は自動で判別しないため、`MONITOR_SQLITE_JOURNAL_MODE=delete` を設定する
  - MariaDB は、`max_rows` や `?limit=` を使うとビューの中の `ORDER BY` を無視することがある(ビューの SQL の中に `LIMIT` を書く)
  - 表のページを表示したウィンドウを 6 つ以上並べると、ブラウザの同時接続数(HTTP/1.1)の上限でほかのページが開けないことがある(HTTP/2 のリバースプロキシを使えば解消する)
  - 32 ビットの Raspberry Pi OS 用の Docker イメージはない(pipx などで直接インストールする)

## [2.3.1] - 2026-06-17

> Dependabot が検出した依存パッケージの脆弱性（19 件）をまとめて解消するセキュリティ
> パッチリリース。アプリのコード・公開 API に挙動変更はなし。

### Security
- **starlette `0.46.2` → `1.3.1`** — 7 件の脆弱性を修正（CVE-2025-54121 / CVE-2025-62727 /
  CVE-2026-48710 / CVE-2026-48817 / CVE-2026-48818 / CVE-2026-54282 / CVE-2026-54283。
  `request.form()` の `max_fields`/`max_part_size` が `application/x-www-form-urlencoded`
  で無視される DoS など）。`CORSMiddleware` を直接 import しているため依存に明示宣言し、
  下限を `>=1.3.1,<2.0` に固定
- **python-multipart `0.0.9` → `0.0.32`**（下限 `>=0.0.31`）— 8 件の脆弱性を修正
  （CVE-2024-53981 / CVE-2026-24486 / CVE-2026-40347 / CVE-2026-42561 / CVE-2026-53537 /
  CVE-2026-53538 / CVE-2026-53539 / CVE-2026-53540。マルチパート解析時の ReDoS / リソース枯渇）
- **pg8000 `1.31.4` → `1.31.5`**（下限 `>=1.31.5`）— CVE-2025-61385 を修正
- **fastapi 下限を `>=0.115` → `>=0.133`** — fastapi `<0.133` は starlette を `<1.0` に固定して
  おり patched starlette と両立しないため引き上げ（解決後 `0.137.1`）。public API 変更なし
- **Pygments `2.19.2` → `2.20.0`**（推移的依存）— CVE-2026-4539 を修正
- **black `24.10.0` → `26.5.1`**（開発依存）— CVE-2026-32274 を修正。`.pre-commit-config.yaml`
  と `tools/precommit-bundle/` の black rev も同期。26.x の stable style に追従して再整形
- **pytest `8.4.1` → `9.1.0`**（開発依存）— CVE-2025-71176 を修正

## [2.3.0] - 2026-06-15

> 2.1.0 以降の v2.2(外部ツール連携)・v2.3(UI 刷新・ダークテーマ・ダッシュボード)
> と、コードレビュー起点の堅牢化/高速化/セキュリティ修正をまとめて公開。下の
> 「2.2.0」節の integrations 機能も本リリースに同梱(PyPI は 2.1.0 → 2.3.0)。

### Added (UI redesign — dashboard & dark theme)
- **ダッシュボードホームページ** — ホームを `chart` 付きビューのミニチャートグリッド主体に刷新。
  グラフなしビューはリンク一覧として下部に表示。グリッド列数は `DashboardConfig.columns`(1〜4)で変更可
- **`DashboardConfig`** — `MonitorConfig.dashboard` に `views`(表示するビューの明示指定)と
  `columns`(列数)を追加。`dashboard.views` に `chart` なしビューを指定すると起動時エラー
- **`ViewDef.group`** — ナビ・ビュー一覧でのセクション名フィールドを追加。サイドバーと
  ホームのビュー一覧でグループ見出しが表示される
- **ダークテーマ** — `theme.js` が `localStorage["monitor-theme"]` を読んで `<html data-theme>` を設定(FOUC なし)。
  ヘッダーのトグルボタン(🌙/☀️)でライト / ダーク切替。`monitor:themechange` イベントで Chart.js の色も即時更新
- **CSS 変数 `--chart-grid` / `--chart-tick`** — グリッド線・目盛り色をテーマ変数で制御。
  ライト既定値はそれぞれ `rgba(100,116,139,0.18)` / `#475569`
- **ビューページのテーブル折りたたみ** — `chart` 付きビュー(`/table/<view>`)でチャートを最上部に配置し、
  データテーブルを `<details>` で折りたたみ表示。`#row-count` バッジで行数を表示
- **`MonitorChart.create()` compact オプション** — `{ compact: true }` で凡例・軸タイトルを省略し
  目盛りを絞ったミニ表示(ダッシュボードカード用)

### Security
- **埋め込み JSON の `</script>` 混入による XSS を防止(#S1)** — `<script
  type="application/json">` に埋め込む dashboard/kiosk/chart の JSON を、`<` `>`
  `&` と行区切り(U+2028/U+2029)を `\uXXXX` へ置換して無害化。ビュータイトルや
  チャートラベル等の config 由来文字列に `</script>` を含めても script タグを
  閉じられない(`JSON.parse` 後の値は不変)
- **基本的なセキュリティヘッダを付与(#S2)** — 全レスポンスへ
  `X-Content-Type-Options: nosniff` / `X-Frame-Options: SAMEORIGIN` /
  `Referrer-Policy: same-origin` を付与(MIME スニッフィング XSS・クリック
  ジャッキングの基本対策)。厳格な CSP は将来対応
- **network_checker のホスト名を検証(#S3)** — SQL へ直接埋め込むホスト名を
  許可文字(英数字 `. _ - :`)で検証し、不正な値は早期に拒否。手動エスケープ依存を解消

### Fixed
- **パスパラメータの主キーを型変換(#E8)** — URL 上の主キーを主キー列の論理型へ
  coerce してから比較。PostgreSQL/MySQL での `integer = '5'(text)` 型不一致を防止
- **fetch 失敗の可視化(#E9)** — ダッシュボード/KPI/kiosk が取得失敗時に黙って
  古い値を保持していたのを、stale 表示(最終更新時刻・灰の点滅)で明示
- **入力フォームの二重送信ガード(#U3)** — 送信中は submit ボタンを無効化し、連打
  による重複登録を防止
- **ブラウザ通知をオプトインに(#U4)** — ロード時に許可ダイアログを出さず、
  「通知を有効化」ボタンのユーザー操作を起点に要求
- **KPI 評価の N+1 解消(#V4)** — 全 KPI を 1 本の読み取り専用コネクションで評価。
  1 件の失敗は rollback で分離
- **取り込みのチャンク挿入(#V5)** — 一括 INSERT を 1000 件ずつに分割し、パラメータ
  上限超過と巨大文によるメモリ圧迫を回避
- **インデックス自動生成(#V6)** — 外部キー列へ索引を自動付与し、`TableDef.indexes` で
  時刻/ウォーターマーク列に索引を宣言可能に。integrations の時系列ビューにも適用
- **SSE が瞬断で恒久的にポーリングへ降格する問題を修正(#U2)** — これまで
  `EventSource.onerror` で即 `close()` していたため、ネットワークの一瞬の切断でも
  二度と SSE に戻らずポーリング固定になっていた。ブラウザ標準の自動再接続を活かし、
  連続失敗が閾値(6 回)を超えたときだけポーリングへ降格するよう変更。接続回復時は
  自動で差分配信(SSE)に戻る

### Changed
- **ruff による import 整列を導入(#M3)** — import 順の不統一を ruff(isort 相当)で
  自動整列し、CI で強制(`code-quality-check`)。差分ノイズを根絶
- **integrations の SQLite 方言依存を明記(#M4)** — procdiag/netdiag/network_checker の
  生成するビュー/KPI が SQLite 方言(`datetime('now',...)` 等)に依存することを docstring
  と integrations ドキュメントに明記(アプリ DB が SQLite 前提)

### Removed
- **LINE Notify 通知チャネルを削除** — LINE Notify は 2025-03-31 にサービス終了済みで、
  常に失敗する死んだ統合だったため除去。`notify=["line"]` チャネル・`MONITOR_LINE_TOKEN`
  設定・`LineNotifier` を削除した。現場スマホへのプッシュが必要な場合は `webhook`
  (汎用 JSON POST)経由を推奨

## [2.2.0] - 2026-06-13 — 2.3.0 に同梱(PyPI 未公開)

### Added (external tool integrations)
- **`SourceDef` / declarative sources** — `MonitorConfig.sources` で SQLite / JSONL / JSON
  ファイルを宣言的に取り込み先テーブルへ紐付けられるようになりました
  (`kind`, `path`, `table`, `watermark_column`, `mapping`, `mode` など)
- **3 コネクタ** — `SqliteSourceConnector`(watermark / mtime 差分)・
  `JsonlSourceConnector`(バイトオフセット差分)・`JsonSourceConnector`(mtime 全置換)
  を `monitor_app/services/connectors.py` に実装
- **`sync-sources` CLI** — `monitor-app sync-sources` で全ソースを一括同期(サーバー不要)
- **3 プリセット** — ツール無改造・読み取り専用で接続:
  - `monitor_app.integrations.procdiag` — CPU / メモリ / PSI / 診断所見
  - `monitor_app.integrations.netdiag` — netdiag watch アラートログ(JSONL)
  - `monitor_app.integrations.network_checker` — ping 結果 SQLite

## [2.1.0] - 2026-06-10

Complete rewrite on **FastAPI + Pydantic** (from Flask), plus manufacturing-focused features.

### Added (shop-floor features)
- **Auto data ingest** — `csv/` folder watching (`MONITOR_INGEST_WATCH`) and bulk
  `POST /api/ingest/{table}` for sensors / PLC / MES
- **Threshold alerts** — declarative `AlertRule`s, edge-triggered notifications
  (console / Webhook / LINE / e-mail), on-screen banner with sound, `/api/alerts`
- **Andon wallboard** — `/kiosk` full-screen rotating views with green/amber/red status light
- **Trend / SPC charts** — `ChartDef` with UCL/LCL/target lines (bundled Chart.js, offline-capable)
- **KPI cards** — scalar-SQL `KpiCard`s with target comparison, `/api/kpis`
- **Operator entry forms** — touch-friendly forms generated from table schema at `/form/{table}`
- **Audit log** — before/after change history with actor (`MONITOR_AUDIT_ENABLED`), `/api/audit`
- **Export** — `/api/views/{view}/export?format=csv|xlsx` (`pip install monitor-app[xlsx]`)

### Changed (v2 architecture)
- Flask → **FastAPI**; flasgger's hand-written Swagger YAML → automatic OpenAPI (`/docs`, `/redoc`)
- dict-based config → **type-safe `MonitorConfig`** (Pydantic). Typos are caught at startup;
  `monitor-app check` validates without starting the server. The legacy v1 dict format
  (`ALLOWED_TABLES` etc.) still loads via a compatibility shim
- Raw f-string SQL → **SQLAlchemy 2.0 Core expression builder** (structural injection safety)
- pandas CSV import → stdlib `csv` with config-driven schema (no more schema clobbering;
  pandas dependency removed)
- `startproject` no longer copies application source — only `config.py`, `.env.example`
  and sample CSVs; the app updates via `pip install -U monitor-app`
- DB settings (`DB_TYPE`, credentials) → `MONITOR_DATABASE_URL` environment variable / `.env`
- API paths: `/api/<table>` → `/api/tables/{table}`, `/api/view/<v>` → `/api/views/{view}`,
  schema list → `/api/schema`
- Polling-only refresh → **Server-Sent Events** with polling fallback
- Vue (CDN) frontend → vanilla JS + bundled assets; modern minimal UI
- click CLI → **Typer** (`runserver`, `import-csv`, `check`, `startproject`)
- Optional API-key auth (`MONITOR_API_KEY`, `X-API-Key` header) for write endpoints;
  CORS now defaults to same-origin (configurable)

### Removed
- Flask, flask-sqlalchemy, flask-cors, flasgger, pandas, toml dependencies
- jQuery / DataTables assets

## [0.1.9] - earlier
- Final Flask-based release.
