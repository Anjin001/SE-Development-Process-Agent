# 离线验收核对说明

本工具不会运行网页，也不会发布项目。它只核对本地 ZIP、独立浏览器记录和事先确认的验收契约，结果说明的是**记录与这些输入是否匹配**。它不会启动浏览器、模型或联网服务，不会解包或执行 ZIP 内的文件。

## Windows：用包内 Python

先解压 SE Agent，在包含 `runtime` 的目录打开 PowerShell。下面的文件名可换成你手边的实际文件；路径中有中文和空格时保留引号。两个 SHA-256 应由独立的验收方事先另行提供，不能从刚收到、尚未验证的报告和契约临时计算后当作可信值。

```powershell
$reportPin = '由独立验收方提供的报告 SHA-256'
$contractPin = '由独立验收方提供的契约 SHA-256'
& '.\runtime\python.exe' -I -S -B -X utf8 '.\验收工具\verify_offline_evidence.py' --zip '.\待核对资料\原始 交付.zip' --report '.\待核对资料\浏览器 记录.json' --contract '.\待核对资料\可信 契约.json' --report-sha256 $reportPin --contract-sha256 $contractPin
```

退出码 0 表示记录匹配，1 表示核对被拒绝，2 通常表示命令参数有误。加 `--json` 可输出机器可读的判定。

- 默认只接受 ZIP **根目录准确的 `index.html`**。必须有实际观测的用例，且通过契约规定的全部用例和视口。空报告、模拟/失败、遗漏/重复/未知用例、过期记录或哈希不符都会拒绝。
- 对已有的受信历史参考记录，可显式加 `--mode independent-reference`。契约必须写明历史 ZIP 中准确的相对路径和原 ZIP、HTML 的 SHA-256。`verified-reference-only` 只表示历史独立参考记录匹配；它不是实际项目交付，不等于模型通过，也不能为项目标记发布。原历史场景是在浏览器中打开同字节 HTML，原 ZIP 是来源证明；这个工具不重跑历史浏览器。重新打 ZIP 或换成同名文件不能靠原证据通过。
- `verified-record-only` 表示新的独立验收记录与信任输入匹配。仍不能替代验收方亲自测试、网页源码安全审查或正式发布流程。SHA-256 能确认字节是否一致，不能证明一个由第三方编写的报告是真的。
- 只接受本地普通文件；ZIP 上限 16 MiB / 256 个成员，展开清单总量 32 MiB，单成员 8 MiB，读取的 HTML 上限 1 MiB。拒绝链接、重复/越界路径、加密或不支持的压缩格式。

## 给提供验收记录的人

契约版本 `offline-evidence-contract-v1`：包含 `mode`、`entry_path`、`archive_sha256`、`entry_sha256`、`engine`、`capture_not_before_utc`、`capture_not_after_utc`、`viewports`。每个视口声明 `pixels` 及不可为空的 `required_cases`。历史契约另填 `legacy_capture_scope`、`legacy_observation_fields`，不得改写旧报告来适配。

新根模式报告版本 `offline-evidence-report-v1`：使用 `artifactKind=root-candidate`、`captureMode=file-url-offline`、`evidenceOrigin=independent-browser`、`productRelease=false`。应记录 `archiveSha`、`entrySha256`、`entryPath`、`engine`、UTC `started` / `ended`、退出状态以及错误/阻断清单。`layouts` 记录 `view`、`viewport`、`docWidth`、`offline=true`；`tests` 逐项记录 `view`、`label`、`docWidth`、`passed=true`、非空 `observed` 数据。请事先确定各用例和受信时间窗，不要照着跑完的报告反填用例。

## 可选：根目录 v2 逐项核对观测值

`offline-evidence-contract-v2` 只用于 **root-candidate**，仍用前面相同 PowerShell 命令和现有 `offline-evidence-report-v1` 报告格式。先由独立验收方确定用例和期望，再采集报告；不允许拿收到的报告抄数据、重算散列，就把它当成已独立验收。v1 与历史独立参考继续使用原来的规则，不要把历史报告改成 v2。

在每个 `viewports.<视口>` 对象里，`expected_observations` 的用例集合须与 `required_cases` 完全相同；每条列出 1–32 个观察字段。示例片段（只是声明格式，不是附带的项目或报告）：

```json
{
  "pixels": [390, 844],
  "required_cases": ["sample.empty", "sample.added"],
  "expected_observations": {
    "sample.empty": {"remaining": 0, "feedbackText": ""},
    "sample.added": {"remaining": 1, "firstDone": false}
  }
}
```

报告 `tests` 的对应项仍必须 `passed:true`，但其 `observed` 的字段名须完全一致，且每个值的**类型和值**都要相等。`false`、整数 `0`、空字符串 `""` 都是有效观测，不等于缺字段、`null`、`"0"`、空格或 `0.0`。只支持布尔值、绝对值不大于 `9007199254740991` 的整数、至多 1024 个 UTF-8 字节的字符串。金额可用整数分或事先约定的固定格式文本；不支持浮点、空值、数组、对象、表达式或脚本。要记录诊断信息，可另放在报告非 `observed` 字段。

`CONTRACT_EXPECTATIONS` 表示预期声明错误；`REPORT_OBSERVATION_FIELDS` 指观察字段增减；`REPORT_OBSERVATION_VALUE` 指类型或值不一致。核对通过会显示匹配的观察字段数，但仍为 `verified-record-only`。它不证明报告采集者没测错、没造假，也不会重新运行网页或发布项目。
