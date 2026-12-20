#!/usr/bin/env python3
"""lexicon_ext.py — H5 多语言子层扩量词库（216 条，基础 24 条在 lexicon_i18n.py）。

设计约束与 lexicon_i18n.py 一致：
- 每条 fact 是真实工程场景（发布/对接/交接/排障）的记录，fid 固定，gold 与语言无关。
- 四语（zh/en/ja/es）人工逐条对齐书写；entity/topic/value 取自脱敏事实池
  governance/data/gr_facts.json（记录 src_fid 以便追溯），不含真人/真库标识。
- 题面用问句、条目用陈述句，题面不出现目标值；旧口径（variants[0]）写进正文作废值，
  避免"照抄旧数"的捷径。
- 216 条 = 4 域 × 54 条；与基础 24 条合并为 240 条（每域 60），生成 240 × 24 = 5760 行。
"""

from __future__ import annotations

import re

LANGS = ("zh", "en", "ja", "es")

# 数值单位本地化模板（只依赖数值 + 单位，单位取值与事实池一致）
UNITS = {
    "个文件": {"zh": "{n} 个文件", "en": "{n} files", "ja": "{n}ファイル", "es": "{n} archivos"},
    "秒": {"zh": "{n} 秒", "en": "{n} seconds", "ja": "{n}秒", "es": "{n} segundos"},
    "个": {"zh": "{n} 个", "en": "{n}", "ja": "{n}個", "es": "{n}"},
    "条": {"zh": "{n} 条", "en": "{n}", "ja": "{n}件", "es": "{n}"},
    "字节": {"zh": "{n} 字节", "en": "{n} bytes", "ja": "{n}バイト", "es": "{n} bytes"},
    "字符": {"zh": "{n} 字符", "en": "{n} characters", "ja": "{n}文字", "es": "{n} caracteres"},
    "次": {"zh": "{n} 次", "en": "{n} times", "ja": "{n}回", "es": "{n} veces"},
    "项": {"zh": "{n} 项", "en": "{n} items", "ja": "{n}項目", "es": "{n} ítems"},
    "处": {"zh": "{n} 处", "en": "{n} places", "ja": "{n}か所", "es": "{n} sitios"},
    "轮": {"zh": "{n} 轮", "en": "{n} rounds", "ja": "{n}輪", "es": "{n} rondas"},
    "%": {"zh": "{n}%", "en": "{n}%", "ja": "{n}%", "es": "{n}%"},
    "GiB": {"zh": "{n} GiB", "en": "{n} GiB", "ja": "{n}GiB", "es": "{n} GiB"},
    "MiB": {"zh": "{n} MiB", "en": "{n} MiB", "ja": "{n}MiB", "es": "{n} MiB"},
    "行": {"zh": "{n} 行", "en": "{n} lines", "ja": "{n}行", "es": "{n} líneas"},
    "ms": {"zh": "{n} ms", "en": "{n} ms", "ja": "{n}ms", "es": "{n} ms"},
    "组": {"zh": "{n} 组", "en": "{n} sets", "ja": "{n}組", "es": "{n} conjuntos"},
    "份": {"zh": "{n} 份", "en": "{n} copies", "ja": "{n}部", "es": "{n} copias"},
    "张": {"zh": "{n} 张", "en": "{n} images", "ja": "{n}枚", "es": "{n} imágenes"},
    "分钟": {"zh": "{n} 分钟", "en": "{n} minutes", "ja": "{n}分", "es": "{n} minutos"},
    "位": {"zh": "{n} 位", "en": "{n} digits", "ja": "{n}桁", "es": "{n} dígitos"},
    "种": {"zh": "{n} 种", "en": "{n} kinds", "ja": "{n}種", "es": "{n} tipos"},
    "维": {"zh": "{n} 维", "en": "{n} dimensions", "ja": "{n}次元", "es": "{n} dimensiones"},
    "KB": {"zh": "{n} KB", "en": "{n} KB", "ja": "{n}KB", "es": "{n} KB"},
    "MB": {"zh": "{n} MB", "en": "{n} MB", "ja": "{n}MB", "es": "{n} MB"},
    "分": {"zh": "{n} 分", "en": "{n} points", "ja": "{n}点", "es": "{n} puntos"},
    "天": {"zh": "{n} 天", "en": "{n} days", "ja": "{n}日", "es": "{n} días"},
    "步": {"zh": "{n} 步", "en": "{n} steps", "ja": "{n}手順", "es": "{n} pasos"},
    "倍": {"zh": "{n} 倍", "en": "{n}x", "ja": "{n}倍", "es": "{n} veces"},
    "毫秒": {"zh": "{n} 毫秒", "en": "{n} ms", "ja": "{n}ミリ秒", "es": "{n} milisegundos"},
}

# 域 → 场景短语（四语）
SCENES = {
    "deploy": {"zh": "发布上线", "en": "release rollout", "ja": "リリース作業", "es": "despliegue de release"},
    "integration": {"zh": "接口对接", "en": "service integration", "ja": "サービス連携", "es": "integración de servicios"},
    "handover": {"zh": "值班交接", "en": "shift handover", "ja": "当番引き継ぎ", "es": "traspaso de turno"},
    "troubleshooting": {"zh": "线上排障", "en": "incident troubleshooting", "ja": "本番障害対応", "es": "diagnóstico de incidentes"},
}

# 句式模板（四语各自书写，轮转组合；{variant} 仅出现在正文，作废旧值）
PATTERNS = {
    "zh": {
        "title": [
            "{scene}·{topic}定为{value}",
            "{topic}以{value}为准",
            "{scene}记录：{topic}={value}",
            "{topic}留档{value}",
        ],
        "body": [
            "{scene}的现行记录写明：{topic}为{value}；此前流传的{variant}已经作废，交接和复核一律以新记录为准。",
            "在{scene}里，{topic}这一项已经核定为{value}，旧值{variant}不再适用，排期或验收时不得沿用。",
            "{scene}留下的口径是：{topic}按{value}执行。有人提到的{variant}来自过期版本，遇到冲突时以本记录为准。",
            "复核{scene}时发现，{topic}的准确值是{value}；早期草稿里的{variant}已被推翻，后续动作按{value}处理。",
            "{scene}复盘确认：{topic}最终定为{value}，不是{variant}。值班或接手时直接引用这条。",
            "关于{scene}中的{topic}，唯一有效记录是{value}；旧口径{variant}已标注失效，不要混用。",
        ],
        "query": [
            "{scene}里，{topic}记录为多少？",
            "按现行口径，{scene}的{topic}是多少？",
            "{scene}复核时，{topic}应以哪个数为准？",
            "接手{scene}前要确认的{topic}是什么？",
            "{scene}中{topic}的现行值是多少？",
            "在{scene}场景下，{topic}最终定成了什么？",
        ],
    },
    "en": {
        "title": [
            "{scene}: {topic} set to {value}",
            "{topic} is fixed at {value}",
            "{scene} record: {topic} = {value}",
            "{topic} recorded as {value}",
        ],
        "body": [
            "The current {scene} record states that {topic} is {value}; the earlier figure of {variant} is void, and handover or review must follow the new record.",
            "For {scene}, {topic} has been confirmed as {value}; the old value {variant} no longer applies and must not be reused in scheduling or acceptance.",
            "The agreed {scene} rule is {topic} = {value}. The {variant} someone quoted comes from an outdated draft; this record wins on conflict.",
            "While reviewing {scene} we found that {topic} is actually {value}; the earlier draft value {variant} was overturned, so act on {value}.",
            "The {scene} postmortem fixed {topic} at {value}, not {variant}. Cite this entry when taking over a shift.",
            "For {scene}, the only valid record for {topic} is {value}; the old figure {variant} is marked stale, so do not mix them.",
        ],
        "query": [
            "In {scene}, what is recorded for {topic}?",
            "Under the current rule, what is {topic} in {scene}?",
            "When reviewing {scene}, which number should {topic} take?",
            "Before taking over {scene}, what must {topic} be confirmed as?",
            "What is the current value of {topic} in {scene}?",
            "In the {scene} scenario, what was {topic} finally set to?",
        ],
    },
    "ja": {
        "title": [
            "{scene}・{topic}は{value}",
            "{topic}は{value}が確定値",
            "{scene}記録：{topic}={value}",
            "{topic}の記録値={value}",
        ],
        "body": [
            "{scene}の現行記録では{topic}は{value}。以前出回った{variant}は無効で、引き継ぎと再確認は新しい記録に従う。",
            "{scene}では{topic}を{value}と確定した。旧値{variant}は適用外であり、日程調整や受入で使ってはならない。",
            "{scene}の合意済みの口径は{topic}={value}。誰かが挙げた{variant}は古い草稿の値で、食い違ったらこの記録を優先する。",
            "{scene}の再確認で{topic}の正しい値は{value}と判明した。初期草稿の{variant}は覆されたため、{value}で進める。",
            "{scene}の振り返りで{topic}は{value}に確定した（{variant}ではない）。当番や引き継ぎではこの記録を引く。",
            "{scene}の{topic}について有効な記録は{value}のみ。旧口径の{variant}は失効済みなので混用しない。",
        ],
        "query": [
            "{scene}で{topic}はいくつと記録されていますか？",
            "現行の口径では、{scene}の{topic}はいくつですか？",
            "{scene}の再確認で、{topic}はどの値を採りますか？",
            "{scene}を引き継ぐ前に確認すべき{topic}はいくつですか？",
            "{scene}における{topic}の現行値はいくつですか？",
            "{scene}の場面で、{topic}は最終的にいくつになりましたか？",
        ],
    },
    "es": {
        "title": [
            "{scene}: {topic} queda en {value}",
            "{topic} se fija en {value}",
            "Registro de {scene}: {topic} = {value}",
            "{topic} registrado como {value}",
        ],
        "body": [
            "El registro vigente de {scene} indica que {topic} es {value}; la cifra anterior de {variant} queda anulada y el traspaso o la revisión deben seguir el registro nuevo.",
            "En {scene}, {topic} quedó confirmado en {value}; el valor viejo {variant} ya no aplica y no debe reutilizarse al planificar ni al aceptar.",
            "El criterio acordado de {scene} es {topic} = {value}. El {variant} que alguien citó viene de un borrador obsoleto; ante la discrepancia manda este registro.",
            "Al revisar {scene} se comprobó que {topic} es en realidad {value}; el valor {variant} del borrador inicial fue refutado, así que se actúa con {value}.",
            "El repaso de {scene} fijó {topic} en {value}, no en {variant}. Cita esta entrada al recibir el turno.",
            "Para {scene}, el único registro válido de {topic} es {value}; la cifra antigua {variant} está marcada como caducada y no se deben mezclar.",
        ],
        "query": [
            "En {scene}, ¿qué figura registrado para {topic}?",
            "Según el criterio vigente, ¿cuál es {topic} en {scene}?",
            "Al revisar {scene}, ¿qué valor debe tomar {topic}?",
            "Antes de recibir {scene}, ¿en qué valor debe confirmarse {topic}?",
            "¿Cuál es el valor vigente de {topic} en {scene}?",
            "En el escenario de {scene}, ¿en qué quedó finalmente {topic}?",
        ],
    },
}

# 每行：(src_fid, domain, topic zh/en/ja/es, value, 作废旧值)
# src_fid 指向治理层脱敏事实池 governance/data/gr_facts.json 的条目（只作素材来源，不带入库）。
ROWS = [
    # ---------------------------------------------------------------- deploy (release → deploy)
    ("rf0040", "deploy", "固定文件数", "fixed file count", "固定ファイル数", "cantidad de archivos fijos", "6 个文件", "4 个文件"),
    ("rf0042", "deploy", "模块映射观察期", "module mapping observation window", "モジュール対応の観察期間", "ventana de observación del mapeo de módulos", "30 秒", "60 秒"),
    ("rf0047", "deploy", "待确认位置数", "pending confirmation count", "確認待ち箇所数", "cantidad de puntos por confirmar", "2 个", "3 个"),
    ("rf0054", "deploy", "P0删除日志条数", "P0 deleted log entries", "P0削除ログ件数", "entradas de log eliminadas P0", "53161 条", "25794 条"),
    ("rf0057", "deploy", "内嵌不崩名长", "inline name length limit", "埋め込み名の限界長", "longitud máxima del nombre incrustado", "11 字节", "15 字节"),
    ("rf0067", "deploy", "名单长度检查", "roster length check", "名簿長チェック", "verificación de longitud de la lista", "15 字符", "20 字符"),
    ("rf0087", "deploy", "ready检查次数", "ready check count", "readyチェック回数", "cantidad de comprobaciones ready", "37 次", "50 次"),
    ("rf0121", "deploy", "成功清理项数", "successfully cleaned items", "成功した清掃項目数", "elementos limpiados con éxito", "409 项", "200 项"),
    ("rf0133", "deploy", "单次调用超时", "per-call timeout", "1回の呼び出しタイムアウト", "tiempo límite por llamada", "15 秒", "30 秒"),
    ("rf0138", "deploy", "日志调用总数", "total log call sites", "ログ呼び出し総数", "total de llamadas de log", "479 处", "300 处"),
    ("rf0162", "deploy", "删除竞态重试上限", "delete race retry limit", "削除競合の再試行上限", "límite de reintentos por carrera de borrado", "3 轮", "5 轮"),
    ("rf0163", "deploy", "目标资产数量", "target asset count", "対象アセット数", "cantidad de activos objetivo", "5 个", "3 个"),
    ("rf0164", "deploy", "基线项数", "baseline item count", "ベースライン項目数", "cantidad de elementos de línea base", "31 项", "30 项"),
    ("rf0197", "deploy", "CI测试项数", "CI test item count", "CIテスト項目数", "cantidad de pruebas de CI", "56 项", "28 项"),
    ("rf0223", "deploy", "测试覆盖率", "test coverage", "テストカバレッジ", "cobertura de pruebas", "90%", "95%"),
    ("rf0235", "deploy", "同PID去重阈值", "same-PID dedup threshold", "同一PIDの重複排除しきい値", "umbral de deduplicación por PID", "3 次", "2 次"),
    ("rf0240", "deploy", "构建错误数", "build error count", "ビルドエラー数", "cantidad de errores de compilación", "0 个", "1 个"),
    ("rf0268", "deploy", "清理后工作区占用", "workspace usage after cleanup", "清掃後のワークスペース使用量", "uso del espacio tras la limpieza", "11.61 GiB", "12 GiB"),
    ("rf0292", "deploy", "入口元数据长度", "entry metadata length", "エントリメタデータ長", "longitud de metadatos de entrada", "16 字节", "32 字节"),
    ("rf0293", "deploy", "请求长度", "request length", "リクエスト長", "longitud de la petición", "56 字节", "64 字节"),
    ("rf0296", "deploy", "失败项数", "failed item count", "失敗項目数", "cantidad de elementos fallidos", "18 项", "12 项"),
    ("rf0314", "deploy", "零起计数请求数", "zero-based request count", "0始まりリクエスト数", "cantidad de peticiones desde cero", "2 次", "3 次"),
    ("rf0337", "deploy", "HEAD口径行差", "HEAD line delta", "HEAD基準の行数差", "diferencia de líneas según HEAD", "151 行", "145 行"),
    ("rf0338", "deploy", "自动Dump触发阈值", "auto-dump trigger threshold", "自動ダンプのしきい値", "umbral de volcado automático", "180 秒", "120 秒"),
    ("rf0340", "deploy", "公告续期周期", "announce renewal period", "告知の更新周期", "periodo de renovación de anuncios", "5 秒", "10 秒"),
    ("rf0344", "deploy", "文件校验项数", "file check item count", "ファイル検証項目数", "cantidad de verificaciones de archivo", "5 项", "6 项"),
    ("rf0723", "deploy", "分页上限", "page size limit", "ページング上限", "límite de paginación", "200 条", "100 条"),
    ("rf0366", "deploy", "检查项数量", "check item count", "検査項目数", "cantidad de puntos de control", "136 项", "68 项"),
    ("rf0370", "deploy", "前端测试通过数", "frontend tests passed", "フロントテスト通過数", "pruebas de frontend aprobadas", "115 个", "230 个"),
    ("rf0371", "deploy", "后端测试通过数", "backend tests passed", "バックエンドテスト通過数", "pruebas de backend aprobadas", "212 个", "424 个"),
    ("rf0391", "deploy", "镜像测试通过项", "image tests passed", "イメージテスト通過項目", "pruebas de imagen aprobadas", "112 项", "224 项"),
    ("rf0394", "deploy", "单测通过数", "unit tests passed", "単体テスト通過数", "pruebas unitarias aprobadas", "25 项", "30 项"),
    ("rf0407", "deploy", "CI成功条数", "successful CI runs", "CI成功件数", "ejecuciones de CI exitosas", "4 条", "3 条"),
    ("rf0419", "deploy", "总超时阈值", "overall timeout threshold", "総タイムアウトしきい値", "umbral de tiempo total", "10 秒", "5 秒"),
    ("rf0432", "deploy", "单次CALL重试上限", "per-CALL retry limit", "CALLごとの再試行上限", "límite de reintentos por CALL", "3 次", "2 次"),
    ("rf0454", "deploy", "手机发包间隔", "phone packet interval", "端末の送信間隔", "intervalo de envío del teléfono", "250 ms", "500 ms"),
    ("rf0455", "deploy", "省电开关RTT均值", "mean RTT with power saver", "省電力時のRTT平均", "RTT medio con ahorro de energía", "755 ms", "814 ms"),
    ("rf0459", "deploy", "缓冲区大小", "buffer size", "バッファサイズ", "tamaño del búfer", "32 MiB", "16 MiB"),
    ("rf0477", "deploy", "半衰期", "half-life", "半減期", "vida media", "45 秒", "60 秒"),
    ("rf0482", "deploy", "修复点数量", "fix site count", "修正箇所数", "cantidad de puntos de corrección", "3 项", "2 项"),
    ("rf0483", "deploy", "数组目标项数", "target array size", "配列の目標項目数", "tamaño objetivo del arreglo", "5 项", "8 项"),
    ("rf0486", "deploy", "删除行数", "deleted lines", "削除行数", "líneas eliminadas", "116 行", "200 行"),
    ("rf0487", "deploy", "残留整数重载调用", "leftover integer overload calls", "残存する整数オーバーロード呼び出し", "llamadas residuales a sobrecargas enteras", "6 处", "3 处"),
    ("rf0498", "deploy", "PR数量", "PR count", "PR数", "cantidad de PR", "18 个", "12 个"),
    ("rf0689", "deploy", "墙钟回归倍数", "wall-clock regression factor", "実時間の回帰倍率", "factor de regresión de tiempo real", "3.7 倍", "2.5 倍"),
    ("rf0538", "deploy", "worker数量", "worker count", "worker数", "cantidad de workers", "9 个", "8 个"),
    ("rf0553", "deploy", "对拍用例数", "stress-test case count", "突き合わせ用例数", "cantidad de casos de contraste", "1500 组", "1000 组"),
    ("rf0554", "deploy", "对拍失败数", "stress-test failures", "突き合わせ失敗数", "fallos de contraste", "0 次", "1 次"),
    ("rf0715", "deploy", "全量拉取超时", "full-fetch timeout", "全件取得タイムアウト", "tiempo límite de descarga completa", "90 秒", "60 秒"),
    ("rf0567", "deploy", "最优样本量", "optimal sample count", "最適サンプル数", "cantidad óptima de muestras", "40 张", "50 张"),
    ("rf0568", "deploy", "平台训练平均准确率", "mean training accuracy on platform", "学習基盤の平均正解率", "precisión media de entrenamiento en plataforma", "90.5%", "92.4%"),
    ("rf0572", "deploy", "对拍组数", "stress-test set count", "突き合わせ組数", "cantidad de conjuntos de contraste", "4000 组", "2000 组"),
    ("rf0589", "deploy", "资产重传后id变更数", "changed IDs after asset reupload", "アセット再送後のID変更数", "cambios de ID tras resubir activos", "4个", "2个"),
    ("rf0592", "deploy", "全量库规模", "full library size", "全量ライブラリ規模", "tamaño de la biblioteca completa", "2351 条", "4702 条"),
    # ---------------------------------------------------------------- integration (review → integration)
    ("rf0001", "integration", "阻塞重算次数", "blocked recompute count", "ブロック再計算回数", "recálculos bloqueados", "0 次", "1 次"),
    ("rf0002", "integration", "查询周期", "query period", "クエリ周期", "periodo de consulta", "30 分钟", "45 分钟"),
    ("rf0011", "integration", "安装包体积", "installer package size", "インストーラのサイズ", "tamaño del paquete instalador", "197423933 字节", "197423934 字节"),
    ("rf0024", "integration", "场景测试条数", "scenario test count", "シナリオテスト件数", "cantidad de pruebas de escenario", "1 条", "2 条"),
    ("rf0043", "integration", "查询重复次数", "duplicate query count", "重複クエリ回数", "cantidad de consultas repetidas", "95 次", "80 次"),
    ("rf0065", "integration", "镜像节点池规模", "mirror node pool size", "ミラーノードプール規模", "tamaño del grupo de nodos réplica", "64 个", "128 个"),
    ("rf0076", "integration", "文件头大小", "file header size", "ファイルヘッダサイズ", "tamaño de la cabecera del archivo", "616 字节", "512 字节"),
    ("rf0086", "integration", "核对数据库数", "databases checked", "照合したデータベース数", "bases de datos verificadas", "2 个", "1 个"),
    ("rf0099", "integration", "黑盒断言数", "black-box assertion count", "ブラックボックス検証の数", "cantidad de aserciones de caja negra", "46 项", "30 项"),
    ("rf0106", "integration", "P0 级入口数", "P0 entry count", "P0入口数", "entradas de nivel P0", "2 个", "3 个"),
    ("rf0111", "integration", "README同步份数", "README copies synced", "README同期部数", "copias de README sincronizadas", "4 份", "3 份"),
    ("rf0131", "integration", "ID匹配数量", "matched ID count", "ID一致件数", "cantidad de ID coincidentes", "110 个", "62 个"),
    ("rf0135", "integration", "实测次数", "measured run count", "実測回数", "cantidad de mediciones reales", "2 次", "3 次"),
    ("rf0160", "integration", "首次失败重试间隔", "retry delay after first failure", "初回失敗後の再試行間隔", "espera de reintento tras el primer fallo", "3 秒", "5 秒"),
    ("rf0180", "integration", "比较状态", "comparison state count", "比較状態数", "cantidad de estados de comparación", "3 种", "2 种"),
    ("rf0191", "integration", "目录命名日期位数", "date digits in directory name", "ディレクトリ名の日付桁数", "dígitos de fecha en el nombre del directorio", "8 位", "6 位"),
    ("rf0194", "integration", "mark候选时间窗", "mark candidate window", "mark候補の時間枠", "ventana de candidatos mark", "10 分钟", "5 分钟"),
    ("rf0198", "integration", "未重证结构偏移数", "unverified struct offsets", "未再検証の構造体オフセット数", "desplazamientos de estructura sin reverificar", "42 个", "38 个"),
    ("rf0200", "integration", "工具名长度上限", "tool name length limit", "ツール名の長さ上限", "límite de longitud del nombre de herramienta", "64 字节", "32 字节"),
    ("rf0202", "integration", "去重占用降幅", "dedup storage reduction", "重複排除による削減量", "reducción de espacio por deduplicación", "15.29 GiB", "15.30 GiB"),
    ("rf0203", "integration", "释放空间", "freed space", "解放容量", "espacio liberado", "14.65 GiB", "14.66 GiB"),
    ("rf0209", "integration", "文件哈希相同数", "identical file hash count", "ファイルハッシュ一致数", "archivos con hash idéntico", "11 个", "14 个"),
    ("rf0234", "integration", "业务连续时长", "continuous operation duration", "業務連続稼働時間", "duración de operación continua", "301 分钟", "180 分钟"),
    ("rf0267", "integration", "清理释放空间", "space freed by cleanup", "清掃で解放した容量", "espacio liberado por limpieza", "10.28 GiB", "10.5 GiB"),
    ("rf0282", "integration", "通过条目数", "passed case count", "通過ケース数", "casos aprobados", "954 条", "920 条"),
    ("rf0295", "integration", "原生验证项数", "native verification count", "ネイティブ検証項目数", "verificaciones nativas", "188 项", "190 项"),
    ("rf0331", "integration", "采样轮次", "sampling rounds", "サンプリング回数", "rondas de muestreo", "120 轮", "240 轮"),
    ("rf0339", "integration", "局部停留时长", "local dwell duration", "局所滞在時間", "duración de permanencia local", "153 秒", "165 秒"),
    ("rf0341", "integration", "心跳失效期", "heartbeat expiry window", "ハートビート失効時間", "ventana de caducidad del latido", "15 秒", "30 秒"),
    ("rf0345", "integration", "长帧判定阈值", "long-frame threshold", "長フレーム判定しきい値", "umbral de fotograma largo", "50 毫秒", "100 毫秒"),
    ("rf0346", "integration", "连续验收时长", "continuous acceptance duration", "連続受入時間", "duración de aceptación continua", "30 分钟", "60 分钟"),
    ("rf0361", "integration", "根盘总容量", "root disk capacity", "ルートディスク総容量", "capacidad total del disco raíz", "20 GiB", "40 GiB"),
    ("rf0373", "integration", "内联失败次数", "inlining failure count", "インライン失敗回数", "fallos de inline", "5 次", "3 次"),
    ("rf0384", "integration", "覆盖率下限", "minimum coverage", "カバレッジ下限", "cobertura mínima", "90%", "85%"),
    ("rf0395", "integration", "问题覆盖数", "covered issue count", "問題カバー数", "problemas cubiertos", "11 项", "10 项"),
    ("rf0396", "integration", "未验证项数", "unverified item count", "未検証項目数", "elementos sin verificar", "9 项", "7 项"),
    ("rf0700", "integration", "裁决超时", "arbitration timeout", "裁定タイムアウト", "tiempo límite de arbitraje", "25 秒", "15 秒"),
    ("rf0413", "integration", "跳板字节比对", "trampoline byte comparison", "トランポリンのバイト比較", "comparación de bytes del trampolín", "16 字节", "32 字节"),
    ("rf0865", "integration", "验收核对项数", "acceptance check count", "受入照合項目数", "puntos de verificación de aceptación", "8 项", "6 项"),
    ("rf0423", "integration", "文件大小", "file size", "ファイルサイズ", "tamaño del archivo", "25,625,088 字节", "12,812,544 字节"),
    ("rf0429", "integration", "列表分页大小", "list page size", "一覧のページサイズ", "tamaño de página de la lista", "25 条", "50 条"),
    ("rf0438", "integration", "主来源占比", "primary source share", "主要ソースの割合", "proporción de la fuente principal", "93.9%", "85.0%"),
    ("rf0444", "integration", "应用分区写入量", "app partition write size", "アプリ領域の書き込み量", "bytes escritos en la partición de app", "6647184 字节", "33554432 字节"),
    ("rf0467", "integration", "源码净增上限", "net source line limit", "ソース純増行数の上限", "límite de líneas netas añadidas", "20 行", "30 行"),
    ("rf0469", "integration", "理论跳过率", "theoretical skip rate", "理論上のスキップ率", "tasa teórica de omisión", "75%", "50%"),
    ("rf0472", "integration", "建议行数上限", "suggested line limit", "提案行数の上限", "límite de líneas sugeridas", "30 行", "20 行"),
    ("rf0475", "integration", "允许修改文件数", "allowed file change count", "変更許可ファイル数", "archivos modificables permitidos", "3 个文件", "2 个文件"),
    ("rf0480", "integration", "并行构建进程数", "parallel build processes", "並列ビルドのプロセス数", "procesos de compilación en paralelo", "4 个", "2 个"),
    ("rf0489", "integration", "检查连续通过次数", "consecutive passing checks", "連続合格チェック回数", "comprobaciones aprobadas consecutivas", "3 次", "5 次"),
    ("rf0491", "integration", "本地测试通过数", "local tests passed", "ローカルテスト通過数", "pruebas locales aprobadas", "36 项", "24 项"),
    ("rf0495", "integration", "离线测试项数", "offline test count", "オフラインテスト項目数", "cantidad de pruebas sin conexión", "77 项", "65 项"),
    ("rf0497", "integration", "测试耗时", "test duration", "テスト所要時間", "duración de la prueba", "32.598 秒", "28.598 秒"),
    ("rf0499", "integration", "人工审批项数", "manual approval count", "人手承認の項目数", "aprobaciones manuales", "13 项", "9 项"),
    ("rf0544", "integration", "重分发目标数", "redistribution target count", "再配布の対象数", "destinos de redistribución", "7 个", "5 个"),
    # ---------------------------------------------------------------- handover
    ("rf0003", "handover", "门槛时长", "threshold duration", "しきい値時間", "duración del umbral", "5 分钟", "10 分钟"),
    ("rf0006", "handover", "彻底删除确认次数", "hard-delete confirmations", "完全削除の確認回数", "confirmaciones de borrado definitivo", "2 次", "1 次"),
    ("rf0013", "handover", "总连接超时", "total connection timeout", "総接続タイムアウト", "tiempo límite de conexión total", "70 秒", "60 秒"),
    ("rf0048", "handover", "start命令行长度", "start command line length", "startコマンドライン長", "longitud de la línea de comando start", "908 字符", "922 字符"),
    ("rf0074", "handover", "等待超时上限", "wait timeout limit", "待機タイムアウト上限", "límite de espera máximo", "20 秒", "30 秒"),
    ("rf0082", "handover", "DB线程数", "DB thread count", "DBスレッド数", "cantidad de hilos de base de datos", "4 个", "8 个"),
    ("rf0105", "handover", "未闭合入口总数", "total open entries", "未クローズ入口総数", "total de entradas abiertas", "19 个", "24 个"),
    ("rf0107", "handover", "构建签名一致次数", "matching build signatures", "ビルド署名一致回数", "firmas de compilación coincidentes", "10 次", "20 次"),
    ("rf0119", "handover", "候选包数量", "candidate package count", "候補パッケージ数", "cantidad de paquetes candidatos", "63 个", "50 个"),
    ("rf0122", "handover", "未删键数量", "undeleted key count", "未削除キー数", "cantidad de claves sin borrar", "16 个", "8 个"),
    ("rf0128", "handover", "日志时间跨度", "log time span", "ログの時間範囲", "intervalo temporal del log", "158 秒", "300 秒"),
    ("rf0141", "handover", "批量改挂条数", "bulk reattach count", "一括付け替え件数", "reasignaciones masivas", "353 条", "200 条"),
    ("rf0150", "handover", "新增记录数", "newly added records", "新規追加レコード数", "registros añadidos", "65 条", "30 条"),
    ("rf0151", "handover", "记录总数", "total record count", "記録総数", "total de registros", "111 条", "80 条"),
    ("rf0155", "handover", "日志行数", "log line count", "ログ行数", "líneas de log", "1333223 行", "4429914 行"),
    ("rf0159", "handover", "空退重试耗时", "empty-exit retry duration", "空終了リトライ所要時間", "duración del reintento por salida vacía", "1.2 秒", "2.5 秒"),
    ("rf0165", "handover", "CRAFT门限", "CRAFT threshold", "CRAFTしきい値", "umbral de CRAFT", "1000ms", "2000ms"),
    ("rf0179", "handover", "强制结束等待", "forced-termination wait", "強制終了の待機", "espera de cierre forzado", "200 毫秒", "500 毫秒"),
    ("rf0236", "handover", "批次重试间隔", "batch retry interval", "バッチ再試行間隔", "intervalo de reintento por lote", "500 毫秒", "1000 毫秒"),
    ("rf0254", "handover", "执行阶段发现周期", "execution discovery period", "実行段階の検出周期", "periodo de detección en ejecución", "3 秒", "5 秒"),
    ("rf0279", "handover", "坏清单拒绝数", "rejected bad manifests", "不良マニフェストの拒否数", "manifiestos inválidos rechazados", "7 份", "5 份"),
    ("rf0299", "handover", "差异行数", "differing line count", "差分行数", "líneas con diferencias", "0 行", "1 行"),
    ("rf0301", "handover", "验证时长", "verification duration", "検証時間", "duración de la verificación", "30 分钟", "60 分钟"),
    ("rf0342", "handover", "补区后总行数", "total lines after backfill", "補完後の総行数", "líneas totales tras el relleno", "240 行", "257 行"),
    ("rf0353", "handover", "确认超时阈值", "confirmation timeout threshold", "確認タイムアウトのしきい値", "umbral de tiempo de confirmación", "3000 毫秒", "5000 毫秒"),
    ("rf0355", "handover", "恢复事件条数", "recovered event count", "復旧イベント件数", "eventos recuperados", "12807 条", "15000 条"),
    ("rf0383", "handover", "归档产物数量", "archived artifact count", "アーカイブ成果物数", "artefactos archivados", "2 份", "3 份"),
    ("rf0390", "handover", "积压代码分组推送数", "grouped pushes of backlog code", "滞留コードのグループ別プッシュ数", "envíos agrupados de código pendiente", "4 组", "3 组"),
    ("rf0401", "handover", "校验条目数", "verified entry count", "検証エントリ数", "entradas verificadas", "4685 条", "2000 条"),
    ("rf0412", "handover", "有效记录数", "valid record count", "有効レコード数", "registros válidos", "5021条", "10000条"),
    ("rf0463", "handover", "源文件行数上限", "source file line limit", "ソースファイル行数上限", "límite de líneas por archivo fuente", "600 行", "800 行"),
    ("rf0464", "handover", "诊断显示条数", "diagnostic display count", "診断表示件数", "entradas mostradas en diagnóstico", "8 条", "10 条"),
    ("rf0484", "handover", "原数组项数", "original array item count", "元配列の項目数", "elementos del arreglo original", "12 项", "10 项"),
    ("rf0494", "handover", "离线测试耗时", "offline test duration", "オフラインテスト所要時間", "duración de pruebas sin conexión", "143.724 秒", "120.500 秒"),
    ("rf0511", "handover", "清理触发阈值", "cleanup trigger threshold", "清掃トリガーのしきい値", "umbral de activación de limpieza", "98%", "95%"),
    ("rf0512", "handover", "tmp文件保留时长", "tmp file retention", "tmpファイルの保持期間", "retención de archivos tmp", "1 天", "2 天"),
    ("rf0524", "handover", "撤腿需改处数", "revert change sites", "撤回時の修正箇所数", "puntos a cambiar al revertir", "7 处", "5 处"),
    ("rf0531", "handover", "同步对象数", "sync target count", "同期対象数", "objetos sincronizados", "1967 个", "1900 个"),
    ("rf0563", "handover", "深挖取条数", "deep-dive item count", "深掘り取得件数", "elementos tomados en la revisión profunda", "30 条", "50 条"),
    ("rf0576", "handover", "分发目标数", "distribution target count", "配布先数", "destinos de distribución", "14 个", "12 个"),
    ("rf0591", "handover", "子集库规模", "subset library size", "サブセット庫の規模", "tamaño de la biblioteca de subconjunto", "640 条", "1280 条"),
    ("rf0625", "handover", "格式示例数量", "format example count", "形式サンプル数", "cantidad de ejemplos de formato", "4 个", "6 个"),
    ("rf0640", "handover", "换题步骤数", "question swap steps", "問題差し替え手順数", "pasos para cambiar de pregunta", "5 步", "4 步"),
    ("rf0641", "handover", "限流间隔", "rate-limit interval", "レート制限の間隔", "intervalo de limitación de tasa", "12 秒", "15 秒"),
    ("rf0684", "handover", "非法值清零数", "cleared invalid values", "不正値のクリア数", "valores inválidos puestos a cero", "145 条", "124 条"),
    ("rf0698", "handover", "实测胜率", "measured win rate", "実測勝率", "tasa de éxito medida", "25.0%", "50.0%"),
    ("rf0751", "handover", "等锁超时上限", "lock wait timeout limit", "ロック待機タイムアウト上限", "límite de espera de bloqueo", "120 秒", "60 秒"),
    ("rf0764", "handover", "改动处数", "changed site count", "変更箇所数", "puntos modificados", "6 处", "5 处"),
    ("rf0788", "handover", "梳理页行数", "page line count after cleanup", "整理後のページ行数", "líneas de la página tras el reordenado", "449 行", "1664 行"),
    ("rf0835", "handover", "里程碑数量", "milestone count", "マイルストーン数", "cantidad de hitos", "5 个", "3 个"),
    ("rf0858", "handover", "模型输出维度", "model output dimensions", "モデル出力次元数", "dimensiones de salida del modelo", "2560 维", "1024 维"),
    ("rf0861", "handover", "召回条数上限", "recall limit", "想起件数上限", "límite de recuperación", "10 条", "20 条"),
    ("rf0871", "handover", "整改复审项数", "remediation re-review items", "是正再審項目数", "puntos de revisión de correcciones", "7 项", "5 项"),
    ("rf0874", "handover", "粘贴图片数", "pasted image count", "貼り付け画像数", "imágenes pegadas", "13 张", "9 张"),
    # ---------------------------------------------------------------- troubleshooting (oncall → troubleshooting)
    ("rf0004", "troubleshooting", "收发包持续时长", "packet exchange duration", "送受信パケットの継続時間", "duración del intercambio de paquetes", "45 秒", "30 秒"),
    ("rf0005", "troubleshooting", "落地响应时延", "landing response latency", "着地応答遅延", "latencia de respuesta al aterrizar", "96 毫秒", "120 毫秒"),
    ("rf0012", "troubleshooting", "请求体上限", "request body limit", "リクエストボディ上限", "límite del cuerpo de la petición", "8MiB", "16MiB"),
    ("rf0023", "troubleshooting", "业务不变量条数", "business invariant count", "業務不変条件の数", "cantidad de invariantes de negocio", "5 条", "3 条"),
    ("rf0058", "troubleshooting", "stolen字节数", "stolen byte count", "stolenバイト数", "bytes robados", "15 字节", "12 字节"),
    ("rf0096", "troubleshooting", "资源校验项数", "resource check count", "リソース検証項目数", "verificaciones de recursos", "5 项", "3 项"),
    ("rf0112", "troubleshooting", "接管等待时长", "takeover wait duration", "引き継ぎ待機時間", "duración de espera de toma de control", "90 秒", "60 秒"),
    ("rf0117", "troubleshooting", "FIFO等待超时", "FIFO wait timeout", "FIFO待機タイムアウト", "tiempo límite de espera FIFO", "20 秒", "15 秒"),
    ("rf0118", "troubleshooting", "看门狗重启周期", "watchdog restart period", "ウォッチドッグ再起動周期", "periodo de reinicio del watchdog", "60 秒", "30 秒"),
    ("rf0134", "troubleshooting", "终止等待时长", "termination wait duration", "終了待機時間", "duración de espera de terminación", "2 秒", "5 秒"),
    ("rf0148", "troubleshooting", "未跟踪文件删除数", "untracked files deleted", "未追跡ファイルの削除数", "archivos no rastreados eliminados", "617 个", "625 个"),
    ("rf0149", "troubleshooting", "保留未跟踪文件数", "untracked files kept", "未追跡ファイルの保持数", "archivos no rastreados conservados", "8 个", "6 个"),
    ("rf0161", "troubleshooting", "巡检与修复次数", "inspection and repair count", "巡回と修復の回数", "inspecciones y reparaciones", "7184 次", "3592 次"),
    ("rf0170", "troubleshooting", "宿主等待超时", "host wait timeout", "ホスト待機タイムアウト", "tiempo límite de espera del host", "60 秒", "30 秒"),
    ("rf0187", "troubleshooting", "合入提交数", "merged commit count", "取り込みコミット数", "commits integrados", "4 个", "3 个"),
    ("rf0237", "troubleshooting", "轮转保留上段", "retained rotated segment", "ローテーション保持の前段", "segmento retenido en rotación", "1 GiB", "2 GiB"),
    ("rf0273", "troubleshooting", "报告触发周期", "report trigger period", "レポート通知周期", "periodo de disparo del informe", "10 分钟", "20 分钟"),
    ("rf0280", "troubleshooting", "WOW64改写字节数", "WOW64 rewritten bytes", "WOW64書き換えバイト数", "bytes reescritos por WOW64", "56 字节", "64 字节"),
    ("rf0281", "troubleshooting", "失败条目数", "failed entry count", "失敗エントリ数", "entradas fallidas", "46 条", "30 条"),
    ("rf0315", "troubleshooting", "打包文件数", "packaged file count", "パッケージ内ファイル数", "archivos empaquetados", "424 个", "380 个"),
    ("rf0316", "troubleshooting", "产物长度差异", "artifact length difference", "成果物の長さの差", "diferencia de longitud del artefacto", "35 字节", "20 字节"),
    ("rf0317", "troubleshooting", "进程创建延迟", "process creation delay", "プロセス生成遅延", "retardo de creación del proceso", "14 秒", "20 秒"),
    ("rf0318", "troubleshooting", "接口中断次数", "API interruption count", "インターフェース中断回数", "interrupciones de la interfaz", "2 次", "3 次"),
    ("rf0362", "troubleshooting", "日志占用", "log storage usage", "ログ使用量", "uso de almacenamiento de logs", "9.6 GiB", "4.8 GiB"),
    ("rf0363", "troubleshooting", "单Hook默认超时", "default per-hook timeout", "単一フックの既定タイムアウト", "tiempo límite por hook", "1 秒", "2 秒"),
    ("rf0408", "troubleshooting", "共享文件校验数", "shared file check count", "共有ファイル検証数", "verificaciones de archivos compartidos", "36 个", "30 个"),
    ("rf0414", "troubleshooting", "实机验证时长", "on-device verification duration", "実機検証時間", "duración de verificación en equipo real", "30 分钟", "60 分钟"),
    ("rf0427", "troubleshooting", "判定门限", "detection threshold", "判定しきい値", "umbral de determinación", "150 分", "120 分"),
    ("rf0428", "troubleshooting", "检测项分值", "detection item score", "検査項目の配点", "puntaje del ítem de detección", "50 分", "25 分"),
    ("rf0431", "troubleshooting", "CALL截止期限", "CALL deadline", "CALLの期限", "plazo límite de CALL", "2 秒", "3 秒"),
    ("rf0443", "troubleshooting", "无输入关机阈值", "idle shutdown threshold", "無入力の電源オフしきい値", "umbral de apagado sin entrada", "60 秒", "30 秒"),
    ("rf0458", "troubleshooting", "高忙时中位数", "median at high load", "高負荷時の中央値", "mediana en hora pico", "98.78%", "97.66%"),
    ("rf0460", "troubleshooting", "启用后测试均值", "mean test value after enabling", "有効化後のテスト平均", "media de prueba tras activar", "7.978 ms", "10.011 ms"),
    ("rf0471", "troubleshooting", "行数上限", "line count limit", "行数上限", "límite de líneas", "400 行", "300 行"),
    ("rf0478", "troubleshooting", "总改动行数上限", "total changed line limit", "総変更行数の上限", "límite total de líneas modificadas", "220 行", "300 行"),
    ("rf0479", "troubleshooting", "回归通过项数", "regression passes", "回帰テスト通過項目数", "elementos que pasan la regresión", "128 项", "64 项"),
    ("rf0488", "troubleshooting", "EPERM延迟重试", "EPERM delayed retry", "EPERM遅延リトライ", "reintento diferido por EPERM", "25 毫秒", "50 毫秒"),
    ("rf0492", "troubleshooting", "行为验证组数", "behavior verification sets", "挙動検証の組数", "conjuntos de verificación de comportamiento", "40 组", "30 组"),
    ("rf0501", "troubleshooting", "风险项数量", "risk item count", "リスク項目数", "cantidad de elementos de riesgo", "6 项", "4 项"),
    ("rf0504", "troubleshooting", "跟随超时阈值", "follow timeout threshold", "追従タイムアウトのしきい値", "umbral de tiempo de seguimiento", "30 秒", "60 秒"),
    ("rf0515", "troubleshooting", "测试用例总数", "total test cases", "テストケース総数", "total de casos de prueba", "83 项", "82 项"),
    ("rf0824", "troubleshooting", "转储文件大小", "dump file size", "ダンプファイルサイズ", "tamaño del archivo de volcado", "181MB", "90MB"),
    ("rf0558", "troubleshooting", "模型体积", "model size", "モデルサイズ", "tamaño del modelo", "407MB", "200MB"),
    ("rf0564", "troubleshooting", "改挂条数", "reattach count", "付け替え件数", "reasignaciones", "11 条", "8 条"),
    ("rf0614", "troubleshooting", "公网首拉条数", "first public pull count", "初回公開取得件数", "elementos de la primera descarga pública", "1135 条", "2000 条"),
    ("rf0617", "troubleshooting", "对拍组数", "stress-test set count", "突き合わせ組数", "conjuntos de contraste", "300 组", "200 组"),
    ("rf0618", "troubleshooting", "向量维度", "vector dimensions", "ベクトル次元数", "dimensiones del vector", "768 维", "256 维"),
    ("rf0626", "troubleshooting", "进位次数核对", "carry count check", "繰り上がり回数の照合", "verificación de acarreos", "4 次", "9 次"),
    ("rf0657", "troubleshooting", "单次提交commit数", "commits per push", "1回のコミット数", "commits por envío", "20 个", "15 个"),
    ("rf0665", "troubleshooting", "记忆类型数", "memory type count", "記憶タイプ数", "tipos de memoria", "7 种", "6 种"),
    ("rf0696", "troubleshooting", "成功态禁用时长", "success-state disable duration", "成功状態の無効化時間", "duración de desactivación tras éxito", "3 秒", "5 秒"),
    ("rf0743", "troubleshooting", "崩溃重试周期", "crash retry period", "クラッシュ再試行周期", "periodo de reintento tras caída", "3 秒", "5 秒"),
    ("rf0745", "troubleshooting", "该次提交得分", "score for that submission", "その提出の得点", "puntaje de ese envío", "60 分", "100 分"),
    ("rf0747", "troubleshooting", "失败组数", "failed set count", "失敗組数", "conjuntos fallidos", "0 组", "1 组"),
]

_VAL_RE = re.compile(r"^([-+]?\d[\d,\.]*)\s*(\D+)$")
FID_BASE = 25  # 基础词库 mlf0001..mlf0024，扩量从 mlf0025 起
FID_PREFIX = "mlf"


def _render_value(text: str, lang: str) -> str:
    m = _VAL_RE.match(text)
    if not m:
        raise ValueError(f"lexicon_ext: 非数值值 {text!r}")
    num, unit = m.group(1), m.group(2).strip()
    if unit not in UNITS:
        raise ValueError(f"lexicon_ext: 未知单位 {unit!r} in {text!r}")
    return UNITS[unit][lang].replace("{n}", num)


def _fill(tpl: str, lang: str, scene: str, topic: str, value: str, variant: str) -> str:
    out = tpl.replace("{scene}", scene).replace("{topic}", topic)
    out = out.replace("{value}", value).replace("{variant}", variant)
    return out


def build() -> list:
    facts = []
    for i, (src, domain, zh, en, ja, es, value, variant) in enumerate(ROWS):
        fid = f"{FID_PREFIX}{FID_BASE + i:04d}"
        topics = {"zh": zh, "en": en, "ja": ja, "es": es}
        title, body, query = {}, {}, {}
        for lang in LANGS:
            pat = PATTERNS[lang]
            scene = SCENES[domain][lang]
            topic = topics[lang]
            val = _render_value(value, lang)
            var = _render_value(variant, lang)
            title[lang] = _fill(pat["title"][i % 4], lang, scene, topic, val, var)
            body[lang] = _fill(pat["body"][i % 6], lang, scene, topic, val, var)
            query[lang] = _fill(pat["query"][(i + 2) % 6], lang, scene, topic, val, var)
        facts.append({
            "fid": fid, "domain": domain, "src_fid": src,
            "title": title, "body": body, "query": query,
        })
    return facts


if __name__ == "__main__":
    fs = build()
    print(f"lexicon_ext OK: {len(fs)} facts (fid {fs[0]['fid']}..{fs[-1]['fid']})")
