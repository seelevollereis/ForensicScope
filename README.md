# ForensicScope 第 8 步 · 案件管理与运行历史

**从这里开始**　Windows 下在项目根目录运行以下命令。新环境的安装步骤见文末。若需要在重启后继续查看结果，请在打开镜像前创建或打开案件。

```powershell
$appPython = (Resolve-Path -LiteralPath '.\.venv\Scripts\python.exe').Path
& $appPython -B .\src\main.py
```

| 操作 | No case | 打开案件后 |
|---|---|---|
| 启动恢复或雕刻 | 手选输出父目录 | 自动写入案件的 `runs` |
| 查看结果 | 当前会话的最近分析 | 最近分析及已登记的运行历史 |
| 导出摘要 | 案号可选，按需要填写编制人 | 运行绑定的案号及分析员只读，可另填编制人 |
| 退出再开 | 已发布文件仍保留，软件没有可查询的历史库 | 通过原案件目录重新查询，可离线导出 |

## 第 8 步快速复验

1. 选 **Case → New Case**，填写 **Case reference** 和 **Analyst**，说明可以留空。在镜像目录外选择一个本地父目录，确认 **Case folder** 预览后创建。不同案件可以使用同一显示案号，以目录中的完整编号区分。
2. 用 **Open Image** 打开 Assignment 1 的工作镜像副本。基准建立后，选择 **Verify Again**，待显示 `Match` 再进入 **Root Directory → Read Root Directory**。选中 `?SB_TEST.PDF` 并点击 **Recover Selected**。看到 `History saved` 后记录运行编号。
3. 对同一镜像再次复核、读取根目录，恢复同一条目。核对两次 `Extracted` 记录的编号与输出目录各不相同。单独打开、核验或读取目录不会增加分析记录。
4. 正常退出并重新启动程序。选 **Case → Open Case**，打开原 `case_<case_id>` 文件夹，再选 **Case → Run History**。按镜像、方法或状态筛选，每页 50 条。列表显示短编号，详情给出完整编号、基准、核验、结果、来源及正文摘要。重开后的历史 `Match` 仅说明当时的核验结果。新分析须重新打开并核验镜像。
5. 仅对可丢弃的镜像副本做离线试验。在程序关闭时临时移走该副本，再开案，依次选中两条记录并点击 **Export Selected Run**。默认保存到 `exports`。每次生成新的 `export_<export_id>`，其中的 `summary.pdf` 和 `report.json` 对应同一条原运行。导出不会增加运行数。对于有 PNG 片段尝试的记录，可先选候选和 **Inspect join**，再在导出框勾选 **Include inspected join**。

**登记与恢复**　镜像按案件编号、选择路径、实际路径、长度与基准 SHA-256 共同识别。登记失败时用 **Retry Image Registration**。分析前先登记 `Pending`，分析后以一次 SQLite 事务写入摘要与正文，核对成功后显示 `History saved`。看到 `History not saved` 时保留当前窗口和已发布文件，排除占用后用 **Case → Retry Save** 重试登记。重试复用原编号和结果，不重复执行分析。关闭或切换时放弃重试会丢失内存中的待存副本。

**历史解释**　异常退出留下的未决运行显示为 `Unresolved`，结果和文件数未知，不能导出。正文不一致时显示 `Record inconsistent`。历史查询读取数据库副本，不重新验证外部文件。`Saved run` 表示当时发布过原清单，`Memory only` 表示原清单当时未发布。两种来源在登记成功后均可从数据库查询。**Close Case** 清空当前会话并返回普通模式，保留磁盘上的案件目录。

**范围与保护**　使用本地文件夹，一个案件同时只由一个应用实例写入。保持 `case.sqlite3`、`.writer`、`runs` 和 `exports` 的原有结构。请勿把镜像放进案件目录，也不要把案件建在镜像目录内。归档前先关闭程序。正文摘要能帮助发现内容变化，无法证明数据库的真实性。案件包含原始路径、人员信息及恢复内容，请与公开源码分开保管。工具不提供硬件写保护、账户权限管理或多用户协作。

**代码入口**　`src/case_store.py` 维护四张表与读写校验，`src/case_worker.py` 管理后台任务和会话身份，`src/case_view.py` 提供建案和历史查询。前七步的操作指引中，手动选择分析输出父目录的步骤适用于普通模式。

### 开发与复核

应用沿用 `requirements.txt`，SQLite 使用标准库。独立复核使用另一套 Python，实测为 Python 3.12.14、pypdf 6.21.4、pypdfium2 5.13.0 和 Pillow 13.0.0。将环境变量 `FORENSICSCOPE_PDF_PYTHON` 指向该解释器。完整采集需要课程 Assignment 1 和 3 的实验归档，公开源码包不含这些材料。已取得私有证据包时，可直接对解压后的证据根目录使用独立检查器，另设一个未占用的 `--review-name`。

```powershell
& $appPython -B -m unittest discover -s tests -p 'test_case*.py' -v
& $appPython -B -m unittest discover -s tests -v
$env:QT_QPA_PLATFORM = 'windows'
$evidence = Join-Path (Resolve-Path -LiteralPath '..').Path ('ForensicScope_Step08_Evidence_' + [guid]::NewGuid().ToString('N'))
& $appPython -B -m tests.capture_case_history --evidence-dir $evidence
if ($LASTEXITCODE -eq 0 -and $env:FORENSICSCOPE_PDF_PYTHON) {
    & $env:FORENSICSCOPE_PDF_PYTHON -B .\tests\verify_case_history.py --evidence-dir $evidence
}
```

## 恢复、扫描与导出

**导出最近一次分析**　从 **Root Directory** 完成一次恢复，或在 **File Carving** 完成一次扫描。等后台任务结束后点击主窗口的 **Export Run**，核对镜像名、运行编号、核验状态和文件数，点击 **Choose folder and export**。选择一个位于镜像、分析目录和已有导出目录之外的文件夹。看到 `Export complete` 后，打开新建的 `export_<export_id>` 目录，里面有英文摘要 `summary.pdf` 和完整记录 `report.json`。本功能同样支持分析失败、取消、超限、拒绝和零输出。

**恢复分散存放的 PNG**　点击 **Open Image → Verify Again**，看到 `Match` 后进入 **File Carving**。保留 **PNG**，勾选 **Try two-fragment PNG**，点击 **Scan Image**，将结果写到镜像目录之外。选中结果行，使用 **Inspect join** 按序号查看尝试记录。默认关闭双段搜索，取消 PNG 时也会关闭它。

**从镜像中提取连续文件**　依次选择 **Open Image → Verify Again → File Carving → Scan Image**，在镜像所在目录之外选择结果目录。只要整盘复核显示 `Match`，即使分区页显示 `No MBR signature` 也能扫描。默认识别 PNG、JPEG、PDF 三种格式，不必先读卷或目录。下方第 5–7 步仅用于按 FAT32 目录项恢复。

ForensicScope 只读打开一份非空的本地 `.dd` 或 `.img` 文件，扩展名大小写不限。程序在同一次读取中计算 SHA-256 并保留首扇区，随后分析传统主引导记录（MBR）的四个分区表项，指出可进一步检查的 FAT32 候选分区。复核通过后，可以检查 FAT32 卷参数、各份文件分配表（FAT）的位置及根目录首簇范围，再读取根目录并查看带删除标记的短文件记录。从中选取一条，程序可在连续分配假设下提取文件，并保存操作记录。应用只接受解压后的镜像文件。

## 启动与复核

在 ForensicScope 项目根目录打开 PowerShell。已有本项目虚拟环境时直接运行以下命令。

```powershell
& .\.venv\Scripts\python.exe .\src\main.py
```

1. 点击 **Open Image**，选择镜像。成功打开后，Access 显示 `Read Only`。等待状态变为 `Baseline recorded`，核对文件名、大小与第一行摘要。此时只有一次读取，第二行应为空。
2. 切换到 **Partition Information** 查看 `Baseline snapshot`。表格按实际槽号列出在用分区。悬停在单元格上可查看原始 16 字节和表项偏移，选中一行可查看来源、分区范围和诊断。
3. 点击 **Verify Again**。程序清空上一次复核值，重新打开并完整读取同一路径。两行 SHA-256 均为 64 位十六进制字符。在路径或摘要框内按 Ctrl+A、Ctrl+C 可复制完整内容。
4. 查看底部 **Status** 和 **Details**。UTC Time 显示当前状态的时间，鼠标悬停在第一行摘要上可查看建立基准的时间。
5. 在 `Match` 状态下打开 **Volume Information**。只有一个候选时程序自动选中它。若存在多个候选，先在 **Partition Information** 选中对应的行。两张卷信息表均可滚动，选中单元格后按 Ctrl+C 复制，列之间用制表符分隔。
6. 卷页显示 `FAT32 layout valid` 后，打开 **Root Directory**，点击 **Read Root Directory**。有删除候选时默认定位到第一条候选，否则选中第一条可见记录。按 Ctrl+C 可复制选中的表格行，也可在详情区选择并复制原始字节和区间。
7. 选中唯一一条 `Deleted file candidate`，点击 **Recover Selected**，选择镜像目录之外的结果位置。查看根目录页的提取结论和底部镜像复核状态。

| 状态 | 含义 |
|---|---|
| Baseline recorded | 首次稳定读完，已记录基准，尚无独立的第二次读数。 |
| Match | 两次均稳定读完，长度和 SHA-256 都相同。 |
| Mismatch | 两次均稳定读完，长度或 SHA-256 有差异。原基准保持不变。 |
| Not verified | 无法打开、读取出错，或同一次读取期间检测到变化。查看 Details 后再试。 |
| Cancelled | 本次读取已取消，未提交部分摘要。若此前已有基准，可再次复核。 |

取消文件选择会保留当前结果。确认打开文件会重新建立基准，即使再次选择同一文件也会清除旧基准。想对比变动时请用 **Verify Again**。读取中可以点击 **Cancel**，关闭窗口时应用会等待后台任务释放文件句柄。退出后不保存会话。

## 如何判断分区结果

**分区页检查布局，底部 Verification 比较两次读取的长度和摘要。** 例如，重复读取一份缺少 MBR 签名的镜像时，完全可能同时看到 `No MBR signature` 和 `Match`。

分区定位假设输入从整盘 LBA 0 开始，且每逻辑扇区为 **512 字节**。窗口中的 `Sector size assumed: 512 B` 表示计算假设，程序无法从文件扩展名推断扇区大小。已知使用其他逻辑扇区大小时，请勿采用这里计算的分区范围。

| 分区页状态 | 判断依据 |
|---|---|
| Valid MBR | 四个槽位检查完成。在用项的范围有效且互不重叠，至少有一个 `0x0B` 或 `0x0C` 候选。 |
| Image too short / No MBR signature | 文件不足 512 字节，或偏移 510、511 处的字节不是 `55 AA`，不解码表项。 |
| No partitions | 四个类型码均为零。有残留字节的未使用项会附带提示。 |
| No supported FAT32 partition | 有在用项，当前没有受支持的 FAT32 类型码。 |
| Unsupported layout | 出现 `0xEE`，可能是保护性或混合布局，不允许选择候选。 |
| Invalid layout | 起始 LBA 或长度为零、末端超出镜像，或在用项相互重叠。保留原始记录并排除整表。 |
| Analysis error | 解析器发生异常，成功读取的摘要仍保留。再次复核可重试解析。 |

每个扇区号乘以 512 得到字节偏移。起点为 `start = LBA × 512`，排他末端为 `end = start + 扇区数 × 512`。区间 `[start, end)` 可以恰好终止于镜像总长度，两个区间也可以首尾相接。启动标志异常只提示，不参与定位。

只有一个候选时自动选中，多个候选时需手动选择。点击 **Verify Again** 时暂停使用旧选择，复核失败、取消或不一致时隐藏旧分区。只有 `Match` 且选中了有效候选，窗口才提供与基准摘要、长度绑定的分区范围。类型码只用于筛选候选，卷页还会独立检查卷参数。

## 如何核对卷布局

点击 **Verify Again** 时，程序在计算全镜像 SHA-256 的同一次顺序读取中，暂存每个候选分区的卷引导记录（VBR）首扇区。每个候选最多 512 字节，最多四个。只有镜像长度、摘要、槽号和分区范围都通过复核，且分析员已选中该候选，程序才解析 BIOS 参数块（BPB）。切换页签或候选不再读取镜像。重新导入或点击 **Verify Again** 会清除旧布局。读取根目录时的状态变化见下文。

**Volume Information** 左表列出 17 项原始字段。Offset 从 VBR 的第 0 字节算起，Raw bytes 按磁盘顺序显示，数字按小端无符号整数解码。右表的偏移从整盘第 0 字节算起，End excl. 不含末端字节。根目录首簇属于数据区，计算总大小时不要重复相加。`Partial cluster` 是卷内不足一簇的余量，`Outside volume` 是分区末尾未被卷占用的空间。两者只在非零时显示。

| 卷页状态 | 含义与操作 |
|---|---|
| Verification required / Verifying | 需要点击 **Verify Again** 或等待复核完成。 |
| No eligible partition / Select a FAT32 candidate | 查看分区页的诊断，或选择一个有效候选。 |
| FAT32 layout valid | 参数与范围通过检查。可查看保留区、各份 FAT、完整数据簇和根目录首簇的范围。 |
| Invalid BPB | 长度、签名、字段、簇数、表容量或范围冲突。若能定位到字段，左表自动选中该行，右侧列出实测值和约束。 |
| Unsupported sector size / Unsupported FAT count / Unsupported FAT32 version | 本版仅处理每扇区 512 字节、1 或 2 份 FAT、版本 0.0 的卷。 |
| Verify again to capture this volume | 本次读取没有对应快照。重新复核以采集该分区的首扇区。 |
| Analysis error | 卷解析异常。可重试，已完成的摘要与分区结论仍保留。 |

程序根据保留扇区数和各份 FAT 的长度确定数据区起点，用剩余扇区数整除每簇扇区数得到完整簇数。至少需要 65,525 个完整簇，每份 FAT 要能容纳全部数据簇和两个保留表项。簇号从 2 开始，根目录首簇按 `BPB_RootClus` 的实测值映射。`BPB_ExtFlags` 可声明镜像模式或活动表，低四位的索引从 0 开始，界面中的 FAT 编号从 1 开始。隐藏扇区数与 MBR 起点不符时沿用 MBR 起点，辅助扇区指针越界时也只提示警告。

**`Match` 和 `Invalid BPB` 可以同时成立。** 前者说明两次读取一致，后者说明同一份镜像中的卷结构未通过校验。若建立基准后再改动临时副本，复核会得到 `Mismatch`，此时不显示卷布局。

## 读取根目录

以 **Root Directory** 的清单为起点，选中一行即可查看来源区间、原始 32 字节、属性、声明的文件长度、首簇范围和诊断。表格按根目录簇链顺序排列。`Entry index` 从 0 开始，包含已跳过的长名槽。`Offset (B)` 是相对于整盘镜像的绝对偏移。目录链跨越不相邻簇时，后一行的偏移可能比前一行小。可以拖动分隔条调整表格与详情区的高度。

**每点击一次 Read Root Directory 都会再读取一次完整镜像。** 程序仅打开一个只读句柄，先取得所选根目录链需要的 FAT 表项，再回到镜像开头按 1 MiB 分块重算 SHA-256。在这次顺序读取中，程序收集目录簇并逐字节核对预读过的表项。导入、复核、读取目录一共进行三次全盘读取，另有少量表项预读。切换页签、选择记录或更换候选分区不会触发磁盘读取。切换分区后需主动读取新目录。

| 目录页结果 | 如何判断 |
|---|---|
| Valid FAT32 layout required / Ready to read | 先通过完整性复核并选择有效卷，然后启动读取。 |
| Reading root directory | 后台正在检查簇链、复核镜像或解析记录。可用 **Cancel** 取消。 |
| Directory read / Empty directory | 按链顺序枚举，首个 `00` 终止整个目录。若末簇恰好填满，可直接在链尾 EOC 结束。长文件名槽单独计数，结束标记不计入记录。 |
| FAT conflict | 镜像模式下，相同簇号在两份 FAT 的低 28 位不同。查看两处偏移、原始值及簇号。只有高四位不同仍能确定链序。指定活动 FAT 时只使用指定的表。 |
| Invalid directory chain / Directory limit reached | 存在环、空闲簇、坏簇、保留值、非法范围，或链超出 2 MiB。保留异常原因，不展示截断的清单。 |
| Analysis error | 解析出错，已完成的完整性结论仍保留。 |
| Mismatch / Not verified | 镜像与基准不同，或读取失败、不稳定。前后两次读取同一物理 FAT 表项必须四字节完全一致。旧目录、分区选择和布局失效，保留原基准，重新复核后再试。 |
| Cancelled | 不提交部分目录。全盘复核完成前取消需要重新复核。复核通过后取消解析，底部保留本次 `Match`。 |

**候选的含义。** `E5` 表示槽已释放。只有名称与属性可解释、长度为正且不超过数据区、首簇有效且不在根目录链中的短文件记录才显示 `Deleted file candidate`。名称首字节以 `?` 表示未知，`05` 开头的在用短名按特殊转义处理。未知 OEM 编码的非 ASCII 字节以 `\xNN` 形式显示。文件系统时间的时区未知，访问字段只有日期，所列时间不能用来确定删除时刻。底部 UTC 时间属于分析操作。

## 恢复一个已删除的短文件

**Recover Selected** 只对当前镜像中唯一选中的 `Deleted file candidate` 生效。选中多行仍可复制，但不能批量提取。打开、复核、读根目录之后，选择候选并点击按钮，选择一处独立结果目录。建议把镜像放在 `evidence`，另建同级的 `results` 保存输出。取消选目录不产生运行。选择镜像目录及其子目录会被拒绝。

程序用目录项的起始簇 S、声明长度 N 和每簇字节数 L 计算 `K = (N + L - 1) // L`。从 S 到 `S + K - 1` 的完整簇都须位于数据区内，并且与根目录实际簇链无交集。镜像模式要求每份 FAT 的相关项低 28 位全部为零，指定活动表时只检查该表。任一必要簇被占用都拒绝整个候选。

计划通过后，恢复再增加一次全盘顺序读取。界面从导入到首次成功恢复合计四次全盘读取，另有读取目录链时的少量预读。恢复时，同一只读句柄提供本轮 SHA-256 的输入、FAT 表项、目录项原值和候选字节。实际写出只取 N 字节，尾簇剩余空间不进入文件。文件会在独立暂存目录中写入，关闭后回读并核对长度和摘要。

| 应查看的位置 | 结果含义 |
|---|---|
| 底部 Verification | `Match` 表示本轮整盘长度和摘要与基准一致。`Mismatch` 或 `Not verified` 时不发布候选，需要重新复核。规划即被拒绝时保留上次复核时间，本次记录为 `Not started`。 |
| 根目录页 | `Extracted (assumed contiguous)` 表示按连续分配假设已提取。`Rejected` 给出拒绝依据，`Cancelled` 和 `Failed` 分别表示取消和运行故障。`Match` 与 `Cluster not free` 可以同时出现。 |
| Original comparison | 正常分析始终为 `Not performed`。测试程序在发布结束后另行读取已知原件，核对字节和摘要。 |

每次成功运行在目标目录产生新的 `run_<uuid>`，其中有 `run.json` 和一个候选文件。文件名按分区槽和目录项偏移生成。仅 PDF、PNG、JPG 使用对应扩展名，其余用 `.bin`。后缀未经过格式验证。记录中包含 UTC 操作时间、镜像前后摘要、分区及目录项来源、原始时间和未知时区、计划区间、各表统计、拒绝原因及实际输出清单。

**Cancel** 可在提交前中止操作。若已完成整盘复核，保留真实读数。拒绝、取消和失败时尽可能保存仅含 `run.json` 的零输出记录。若结果目录不可用或清理失败，查看详情中的原因及暂存位置。已成功发布的运行不会被后续取消或重试覆盖。

## 从整盘雕刻连续文件

切换到第五页后，查看整盘范围和格式开关。每个候选默认最多 16 MiB，可调整为 1–64 MiB。单击 **Scan Image** 选择独立结果位置，取消选择保留原界面。每次确认扫描额外打开镜像一次，按 1 MiB 顺序读完整盘，同时计算 SHA-256。切页、选行和复制详情均使用内存中的记录。扫描期间可点顶部 **Cancel**。Qt 单次同步解码结束后才会响应在此期间发出的取消。

表格按整盘字节偏移排序。起点从零计数，终点不属于文件，如 `[2048, 4096)` 长 2,048 字节。终点未知时长度与终点均留空。选中失败行可查阶段、原因与位置。右侧文本可复制。结果页会分别列出文件头命中数、通过检查数和实际保存数，原件比对保持 `Not performed`。测试程序仅在发布后独立比较参照文件。镜像中的一段合法数据可能属于现存文件、嵌入内容或旧数据，不能据此推断曾被删除。

| 格式与通过标记 | 支持范围与边界 |
|---|---|
| PNG · `Structure checked` | 静态非隔行，检查 IHDR、调色板、各块 CRC、连续 IDAT 的有界解压、行长和过滤值。读完合法 IEND 及 CRC 后结束。 |
| JPEG · `Decoded` | 8 位基线或渐进式 Huffman。按段跳过 APP 和 COM，在熵数据中处理填充、重启与多扫描。结构中必须有 EOI，Qt 必须实际解码出 SOF 指定的尺寸。缺少插件时禁用 JPEG。不能排除局部像素损坏。 |
| PDF · `Parsed` | 1.0–1.7、传统交叉引用表、单次写入、未加密、直接整数流长。核对对象、页树、startxref 和独立的 %%EOF，保留紧邻的一组 CRLF、LF 或 CR。不执行页面内容。可识别的更新、线性化、混合引用或压缩对象流不发布。窗口以外的续写无法排除。 |

连续扫描沿任意字节起点搜索，未启用双段时保留跨块的 11 字节历史以覆盖完整 PNG 尾块。每个起点只处理一次，内嵌、交叠或同内容不同位置分别记录。每张图最多 16,777,216 像素，解码或解压预算 64 MiB。PDF 默认最多 10,000 个对象、64 层嵌套、32 个待核对尾部。单项截断、格式错误、超限、未支持或边界存疑只拒绝该项。超过 4,096 个头、128 个文件或 256 MiB 输出中的任一上限时整批记为 `Incomplete`，不发布部分文件。

每次运行使用独立的 `run_<uuid>`。例如 `png_00000800.png` 的十六进制起点对应十进制偏移 2,048。所有候选均以原始字节暂存并核对回读，主线程再次确认任务有效后才整批发布。正常结束即使零输出也记 `Completed`。镜像不一致、源不稳定、用户取消、目标写入或回读失败均不发布候选，条件允许时保留诊断记录。此前已保存的运行保持不变。

`run.json` 中的 `image` 记录基准与本次复核，`bytes_searched` 和 `image.bytes_read` 区分已搜索与已读取范围。`candidates` 记录签名、检查状态、偏移、失败原因和交叠编号。`outputs` 以候选编号关联相对路径、长度、SHA-256 和十进制半开区间 `source_ranges`。`png_hints` 将头位置与完整 IEND 排他终点分开保存，各最多 4,096 条，截断时标明 `clipped`。

## 重组双碎片 PNG

启用后仍只增加一次整盘顺序读取，与连续雕刻、SHA-256 复核共用数据流。从打开到本次扫描结束共三次整盘读取。程序在读取时保留 32,767 字节跨块历史及尚待检查的连续候选，另为对齐文件头保存向前的内容，为每个完整 IEND 保存其之前的内容。尾部可以先于文件头出现，两个片段之间的距离不受连续文件长度上限约束。整盘读完、文件状态稳定且复核相符后才开始拼接。进度条达到 100% 仅表示读取结束，`Checking PNG joins` 期间仍可取消。

同一文件头先按连续文件检查。连续通过时直接保留，未通过时按文件头 h、IEND 排他终点 t、第一段终点 x、第二段起点 y 的升序搜索。每次按 `[h,x)`、`[y,t)` 拼接，要求 `x < y` 或 `t ≤ h`。h、x、y 必须按 512 字节对齐，t 可以不对齐。512 是搜索粒度。每段至多 64 块（32 KiB），总长还受单候选上限约束。两段必须使同一 PNG 校验器恰好在 t 处结束，遇到有效前缀后仍有多余字节会记 `Boundary mismatch`。连续文件仍支持任意起点，JPEG 和 PDF 只进行连续检查。

例如 `[4608,5632)`、`[2048,3072)` 依次提供 1,024 字节，文件共 2,048 字节。表格中 End 可能小于 Start。按 `source_ranges` 记录顺序取数，长度为各段长度之和。`Reassembled` 表示拼接通过，`Saved` 表示文件已经发布。每个头只保留首个有效解。其他选法可能同样有效，不能据此确定原文件身份或唯一来源。软件不修补 CRC，不重编码，不处理三段以上、非对齐分裂、缺失签名或尾块。只支持与连续检查相同的静态、非隔行 PNG。

| 查看位置 | 如何解释 |
|---|---|
| `run.json → fragments` | `continuous_checks` 计 PNG 连续检查，`pair_count` 计头尾配对，`trial_count` 计实际双段检查，`png_checks` 为两类检查之和。`rejected_by_stage` 汇总双段拒绝，`interrupted` 另计中断。`peak_cache_bytes` 只计片段窗口。 |
| `candidates` | 同一文件头只有一行。`contiguous_check` 保存原诊断，`fragment_status` 区分未对齐、缺尾、无可行组合、穷举、通过或中断等。`trials` 从第 1 次开始记录，`accepted_trial` 给出首次通过序号。切换尝试不会重读镜像。 |
| `trials[].details` | CRC 失败时记录块类型、逻辑与物理块起点、`logical_crc_range`、`crc_source_ranges`、`stored_crc` 和 `computed_crc`。跨分界的字段拆成两段。CRC 所在位置不能单独确定损坏字节。 |
| `outputs` | 通过 `candidate_id` 关联实际保存的文件、`size`、SHA-256 与逻辑顺序的 `source_ranges`。`hit_count`、`passed_count`、`output_count` 分别计文件头、通过的头、已发布的文件。 |

F6 可为窗口预留 64 MiB，每次运行最多 65,536 个头尾配对、16,384 次双段校验。与连续雕刻共享文件数和输出总量上限。超限或必要线索被裁剪时，整批记为 `Incomplete`，撤销已暂存的文件，查看 `global_stop` 和 `fragments.unchecked_heads`。若源仍可读，继续完成摘要核对。`Exhausted` 只表示当前参数下的可行组合都未通过。

## 用课程样本验收

从 `..\..\assignment1\Assignment1_VHD_Experiment_Evidence.zip` 将 `02_working_image.dd` 解压到独立的测试目录。打开该文件应显示 **67,108,864 bytes (64 MiB)**。首次读取后点击 **Verify Again**，未改动的样本应显示 `Match`。两行摘要应与压缩包中 `measurements.json` 的 `working_image_sha256` 一致。

```text
ae84d39de8977bd80de09b84f84a536dcbdf2652fbf8e8e12f7330db66436ca9
```

该值只用于核对课程样本。查看分区页应看到槽 1、类型 `0x0C`、起始 LBA 2,048、扇区数 129,024。表项位于 `[446, 462)`，分区为 `[1048576, 67108864)`，大小 66,060,288 字节（63 MiB）。

切到卷页应看到 `FAT32 layout valid`、126,976 个完整簇、每簇 512 字节和 FAT 镜像模式。以下均为整盘字节偏移。

| 区域 | 起点 | 排他末端 | 长度 |
|---|---:|---:|---:|
| 保留区 | 1,048,576 | 1,064,960 | 16,384 |
| FAT 1 | 1,064,960 | 1,581,056 | 516,096 |
| FAT 2 | 1,581,056 | 2,097,152 | 516,096 |
| 完整数据簇 | 2,097,152 | 67,108,864 | 65,011,712 |
| 根目录首簇（簇 2） | 2,097,152 | 2,097,664 | 512 |

课程记录中的 `data_offset` 为 2,097,664，落在簇 3 的起点。它与数据区起点相差一个簇。

点击 **Read Root Directory** 后，根目录链为 `2 → EOC`，两份 FAT 中对应表项位于偏移 1,064,968 和 1,581,064。目录共两条记录。槽 0 是卷标 `DFIR LAB`，槽 1 是 `?SB_TEST.PDF`，记录范围为 `[2097184, 2097216)`。下一槽首字节为 `00`，扫描止于偏移 2,097,216。

选中槽 1，核对开头的 `E5`、属性 `20`、簇号高低字 `00 00` 和 `03 00`，以及长度字段 `20 C2 00 00`。这些字段指向首簇 3，区间为 `[2097664, 2098176)`，声明长度为 49,696 字节。

点击 **Recover Selected** 后，程序检查簇 3–100，两份 FAT 各 98 项为空闲。源区间为 `[2097664, 2147360)`。末簇只取前 32 字节，排除余下 480 字节。结果 `candidate_s1_e2097184.pdf` 的 SHA-256 应为 `25dcf3fd421a6cfb18b3886b3703c861c5a9ed5c7bf0c4fa084d0460e91bf8c1`。此值仅用于基准 A 的验收。

对照样本为 `..\..\assignment3\Assignment3_Experiment.zip` 中的 `reversed.dd`。其签名位置为 `6C 6D`，应看到 `No MBR signature`，未改动时再次复核应为 `Match`。请勿在原始证据上做写入实验。

## 运行测试

```powershell
& .\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试用 Qt 离屏窗口完成选择、复核、取消和关闭操作，通过临时文件检查同长度修改、还原、读取中变化和错误处理。权限不足和读取故障由测试模拟。路径替换测试使用两份长度和修改时间相同、文件标识不同的临时文件，模拟同一路径改指另一文件。课程压缩包缺失时仅跳过该样本的集成测试。

第 3.1 步的九组场景由 `tests/test_mbr.py` 和 `tests/test_partition_window.py` 覆盖。P01、P04 需要对应压缩包，其余场景可用内存样本或临时文件独立运行。

| 组别 | 核对内容 |
|---|---|
| P01 | 课程 DD 镜像的表项、范围、只读性和复核后绑定的选择。 |
| P02 | 第 3 槽从 LBA 63 开始的 100 个扇区对应 `[32256, 83456)`。首块短读时仍收齐首部，每次只打开一次，不回退重读。 |
| P03 | 短文件、错误签名、空表、空槽残留与异常启动标志。 |
| P04 | 无签名的乱序 PNG 实验镜像仍可做完整性复核。 |
| P05 | 零起点、零长度、精确末端、越界和大整数。4,096 字节测试镜像声明 `[512, 4608)` 时整表排除。 |
| P06 | 相邻、重叠、多个候选手动选择及查看其他类型。 |
| P07 | 其他类型、保护性 MBR 和混合布局。 |
| P08 | 首扇区不动，临时副本最后一位翻转后旧候选失效，还原后重新可用。 |
| P09 | 切换文件、取消、关闭窗口、读取出错和解析异常后的重试。 |

### 第 3.2 步的十组验收

`tests/test_fat32.py` 包含 10 项纯函数测试，`tests/test_volume_window.py` 包含 8 项窗口测试。可单独运行这 18 项，也可只复现越界样本。B01 使用课程镜像，B02–B10 可独立运行。B05 的越界副本在首次读取前生成，B10 仅修改临时副本。

```powershell
& .\.venv\Scripts\python.exe -m unittest tests.test_fat32 tests.test_volume_window -v
& .\.venv\Scripts\python.exe -m unittest tests.test_volume_window.VolumeWindowTest.test_b05_match_does_not_excuse_one_sector_overrun -v
```

| 组别 | 核对内容 |
|---|---|
| B01 | 真实 DD 镜像自动选中槽 1，核对上述范围、17 个字段和源摘要。 |
| B02 | 分区从 LBA 63 开始，单份 FAT，70,000 个簇。根目录簇 5 为 `[346624, 347648)`。卷内余 512 字节，卷外余 1,024 字节。 |
| B03 | 511 字节、错误签名、仅含 FAT32 标签与签名的空参数块，以及不对齐或越界的分区均被拒绝。 |
| B04 | 检查零值、每簇 3 个扇区和旧字段冲突。对不支持的扇区大小、FAT 数量和版本给出独立诊断。 |
| B05 | 卷末端等于分区末端时允许。越界或没有数据区时拒绝。窗口样本的卷末端为 35,138,560，超出分区末端 35,138,048 整整 512 字节。 |
| B06 | 65,524 个簇落在 FAT16 数量区间，65,525 个簇且其余字段有效时通过。 |
| B07 | 每份 FAT 只有 126,848 项而需要 127,012 项时拒绝。根簇 1、126,977、126,978 中仅 126,977 合法。 |
| B08 | 标志 `0x0000` 表示镜像模式，`0x0081` 启用第二份 FAT，`0x0082` 超出两份表的索引范围。指针警告不移动数据区。 |
| B09 | 槽 1、4 的快照跨短读收齐。每次任务只打开一次镜像。切换候选不重读，缺失或截短的快照不能生成布局。 |
| B10 | 修改 BPB 或卷外字节后复核均为 `Mismatch`，还原后重新通过。另测换图、取消、读取故障、解析异常、迟到的完成信号与重试。 |

### 第 3.3 步的十组验收

原有 56 项测试之外，新增 14 项目录解析测试和 14 项后台与窗口测试。下面两条命令分别运行新增测试。全量回归仍用本节开头的命令。

```powershell
& .\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_directory.py' -v
& .\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_directory_window.py' -v
```

| 组别 | 验收内容 |
|---|---|
| D01 | 只读提取 Assignment 1 镜像到临时目录，核对上述两条记录、原始字节和前后摘要。 |
| D02 | 根簇为 5 时排除簇 2 的干扰。在 `2 → 9 → 5` 中得到 33 条记录，槽 16、32 的绝对偏移依次为 2,100,736、2,098,688。 |
| D03 | 首槽结束、跨簇提前结束、末簇填满，确保不解释首个 `00` 以后的残留记录。 |
| D04 | 检查长名、卷标、子目录、特殊首字节、同名记录、属性冲突与根簇重合。 |
| D05 | 高低字合成簇 65,539，对应 `[35652096, 35652608)`。另测空文件、非法簇、午夜和非法日期。 |
| D06 | 自环、多簇环、空闲、保留、坏簇及越界。512 字节簇时 4,096 簇可在上限结束，继续到第 4,097 簇则拒绝。 |
| D07 | 合成镜像在建立基准前就有双表差异，簇 2 的两个值分别为 `0x0FFFFFFF` 和 `0x00000009`。复核为 `Match`，目录页为 `FAT conflict`。另测活动表与高四位差异。 |
| D08 | 预读与顺序复核共用一个句柄。分段短读可收齐，截短和 I/O 异常不提交目录。 |
| D09 | 建立基准后改动目录、镜像末字节或长度，得到 `Mismatch`。仅预读的表项高四位变化则为 `Not verified`。 |
| D10 | 切换分区、取消选择、解析异常、读取及解析时取消、迟到信号、关闭、重命名临时副本和重试。 |

新增场景中只有 D01 依赖课程压缩包。其余场景使用内存数据或合成镜像。重命名测试在 `tests` 下使用自动清理的临时目录，以便在 Windows 上检查关闭后的文件句柄。

### 第 4 步的恢复验收

新增 34 个测试方法，按功能划分为 10 组场景。下列命令需在项目根目录运行。

```powershell
& .\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_recovery*.py' -v
& .\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

| 组别 | 主要检查 |
|---|---|
| R01 | 真实窗口经选图、复核、读目录和恢复后，测试端与课程原件独立比较。 |
| R02–R03 | 零长度、整簇、跨簇、尾簇剩余空间、不同分区起点及末簇越界。 |
| R04–R05 | 占用簇、保留值、坏簇、双表分歧、活动表和高四位。 |
| R06–R07 | 同名项、槽号空缺、多选、过期任务、根目录重合、短读及目录后置。 |
| R08 | 在基准前后分别改动文件内与右端点的一个比特，区分整盘复核和原件比对。 |
| R09–R10 | 取消、关闭、输出错误、暂存被修改、路径隔离、重复运行与目标重名。 |

只有 R01 依赖 Assignment 1 压缩包。若只想在 Windows 上重新生成报告素材，放好课程压缩包后运行下列命令。它通过正式入口在隐藏窗口操作真实控件，替代系统文件选择框，在项目上一级生成独立的 `ForensicScope_Step04_Evidence_<uuid>` 目录。R01 使用课程镜像的临时副本，R04 使用合成数据。每组均保留窗口截图、运行记录与独立检查结果。素材中含本地路径和课程派生文件，公开源码前应与仓库分开。

```powershell
& .\.venv\Scripts\python.exe -B -m tests.capture_recovery
```

### 第 5 步的连续雕刻验收

在项目根目录执行。测试通过临时副本构造对照。课程材料的相对路径为 `../../assignment3/Assignment3_Experiment.zip`、`../../FileCarving.pptx` 和 `../../assignment1/Assignment1_VHD_Experiment_Evidence.zip`。缺少材料时，自动化测试只跳过依赖相应材料的用例。后两条命令生成私有报告素材，分别需要全部三份材料和 Assignment 3 压缩包。请使用 Windows 原生 Qt 平台保存真实截图。

```powershell
& .\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_carving*.py' -v
& .\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
& .\.venv\Scripts\python.exe -B -m tests.capture_recovery
& .\.venv\Scripts\python.exe -B -m tests.capture_carving
& .\.venv\Scripts\python.exe -B -m tests.benchmark_carving
```

C01–C04 验证三种完整文件及去除末尾 12、2、6 字节的截断对照。C05–C06 检查格式错误、伪尾部和 PDF 引用。C07 在 1 MiB 块边界处切开 PNG 文件头，同一镜像还含 JPEG 和 PDF，应提取 60,356 字节。C08–C09 处理重叠、资源限制、取消、换源和写入故障。C10 记录三份碎片镜像的独立端点，F5 不应导出目标 PNG。

界面驱动在项目上一级生成 `ForensicScope_Step05_Evidence_<uuid>`，各用例保留独立比对记录。性能驱动生成 `ForensicScope_Step05_T7_<uuid>.json`，将连续镜像补零到 8、32、64 MiB，每档预热一次再测十次。吞吐量只计源读取、定位和验证，另报包含哈希、暂存、回读及发布的总耗时。缓存未清空。正式源码应与截图、课程压缩包、派生文件、证据日志和虚拟环境分开。

### 第 6 步的重组验收

在项目根目录运行专项测试。正式入口和计时驱动需要私有的 `..\..\assignment3\Assignment3_Experiment.zip`，其中应包含四份 DD、原件及八个间隙样本。Windows 截图使用 Qt 的 windows 平台。仅有源码时，单元测试会注明缺失材料并跳过对应项目。

```powershell
& .\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_png_fragments*.py' -v
& .\.venv\Scripts\python.exe -B -m tests.capture_png_fragments
& .\.venv\Scripts\python.exe -B -m tests.benchmark_png_fragments
```

项目上一级的 `ForensicScope_Step06_Evidence_<uuid>` 保存 G01–G04 的窗口截图、每次运行和独立比对。前三组双段尝试数分别为 0、8、11，均应与原件一致。G04 的 42 次尝试均被拒绝，可选第 11 次查看 IDAT CRC。测试端另作原件比对，应用不接收参照文件。

`ForensicScope_Step06_T7_<uuid>.json` 保存连续和乱序两组启用 F6 的逐次数据。8、32、64 MiB 每档各预热 1 次再测 10 次，按轮交替先后，保留系统缓存。使用 `perf_counter_ns`，扫描用时合计 `read`、`locate`、`collect`、`validate`、`join`、`join_validate` 六项，吞吐量逐次用镜像 MiB 除以扫描秒数。另记整盘哈希、写入、输出哈希、回读与提交。端到端从创建任务计至发布结束，排除样本准备、基准建立及独立比对。用含端点的四分位数统计正式轮次，间隙对照单列。

## 导出与复核单次分析

### 操作与范围

`Export Run` 在当前会话取得恢复或雕刻任务的最终记录且窗口空闲时启用。仅打开或复核镜像不会产生可导出的记录。换行、切换页面以及取消选择文件夹保留原运行。开始新分析、换源和重新核验会清除旧入口。请在这些操作之前保存所需报告。案件模式可通过 **Run History** 查回已登记的分析。

**填写信息**　无案件时 `Case reference` 与 `Prepared by` 均可留空。手填案号显示 `Provided at export`，只填编制人时案件仍显示 `Not recorded`。编制人不会被当成原分析员。案件模式下 `Bound to run` 使用原运行绑定的只读案件资料。对于包含拼接尝试的 PNG，可勾选 **Include inspected join**，选择候选与尝试编号。省略选择时保留总体统计，详细尝试仍在 JSON 中。

**记录失败**　例如扫描前镜像已经变化，本次运行的 `Verification` 显示 `Mismatch`，`Run status` 显示 `Failed`，可直接导出失败阶段、两次摘要与原因。若分析运行目录未能提交，导出窗口会显示警告，选另一个可写目录保留 `Memory only` 记录。请区分候选被拒、没有命中、未完成搜索与任务失败。`Files published` 只统计实际发布的恢复文件。

**取消和重试**　选择已有的可写父目录。程序拒绝向源目录、运行目录、已有导出目录、暂存目录及其子目录写入。两份文件先写入本次私有暂存目录，回读后由主窗口确认运行仍有效，再一起发布。提交前点击 **Cancel export** 可取消。失败后检查提示并重新选择目录即可，重复导出沿用同一 `run_id`，每次都有独立的 `export_id`。报告可能包含姓名、文件名和错误路径，应按案件材料保管。

### 记录与解释

`src/run_report.py` 从最终记录构造公共字段，`src/report_pdf.py` 用 Qt 排版，`src/report_output.py` 负责后台写入、复核与成对发布，`src/report_dialog.py` 管理选择与重试。导出仅使用分析结束时的记录。它不会重扫镜像、重新打开提取文件、比对原件或修改原 `run.json`。文件摘要描述分析当时的内容，无法说明导出时这些文件是否已变化。

UTF-8 的 `report.json` 含 `schema_version`（`forensicscope.run-report/1`）、`common` 和 `record`。后者保留完整原记录、空值及数组顺序。PDF 取自同一份 `common`。

| 字段 | 核对方法 |
|---|---|
| `export`、`case`、`run` | 分辨编制人与分析员、手填与已绑定信息、导出时间与原始运行时间。`Saved run` 表示原清单已保存。 |
| `image`、`parameters` | 核对基准与实际读取的长度、SHA-256、核验结果及本轮使用的分区、目录项或扫描配置。 |
| `counts`、`findings` | 区分命中、检查通过、实际发布、连续检查与拼接尝试。若选择拼接诊断，连续候选的诊断另列。 |
| `artifacts` | `artifact_id` 为文件序号，`candidate_id` 引回原候选。`source_ranges` 是从零开始、左闭右开的字节区间。按列表顺序拼接，乱序片段的第二段可能位于较低地址。相同摘要的不同文件各占一项。 |

### 第 7 步复验

在项目根目录以 PowerShell 执行。应用只需原 `requirements.txt`。专项自动化测试使用临时合成样本，无需外部课程材料。入口也支持 `from src.main import MainWindow`。

```powershell
$appPython = (Resolve-Path -LiteralPath '.\.venv\Scripts\python.exe').Path
& $appPython -B -m unittest discover -s tests -p 'test_run_report*.py' -v
& $appPython -B -m unittest discover -s tests -v
& $appPython -B .\src\main.py
```

完整窗口采集需保留上文所述课程样本与目录关系，单独的源码包不含这些材料。PDF 复核另用 Python 3.12 环境，以下三个库只供独立检查器使用。已配置 `FORENSICSCOPE_PDF_PYTHON` 时可直接使用对应解释器。

```powershell
$pdfPython = $env:FORENSICSCOPE_PDF_PYTHON
if ([string]::IsNullOrWhiteSpace($pdfPython)) {
    $reviewEnv = Join-Path (Resolve-Path -LiteralPath '..').Path '.venv-review'
    py -3.12 -m venv $reviewEnv
    $pdfPython = Join-Path $reviewEnv 'Scripts\python.exe'
    & $pdfPython -m pip install pypdf==6.21.4 pypdfium2==5.13.0 Pillow==13.0.0
}
$env:QT_QPA_PLATFORM = 'windows'
$evidence = Join-Path (Resolve-Path -LiteralPath '..').Path ('ForensicScope_Step07_Evidence_' + [guid]::NewGuid().ToString('N'))
& $appPython -B -m tests.capture_run_report --evidence-dir $evidence
if ($LASTEXITCODE -eq 0) {
    & $pdfPython -B .\tests\verify_run_report.py --evidence-dir $evidence
}
```

采集脚本要求全新目录。已有证据包可单独解压，将 `$evidence` 设为包含 `cases.json` 的目录，直接执行最后一条检查命令并追加 `--review-name review_repeat`。每次复查都应选择未占用的 `review` 前缀目录。检查器对照原记录、JSON、实际提取文件与 PDF 可见字段，渲染每一页，在 `summary.json` 中列出差异、反例与未能实测的路径类型。原件和临时镜像的逐字节比对发生在采集阶段，复核时使用留存记录。

## 在新环境中运行

已验证环境为 Windows 11 x64、Python 3.15.2 和 PySide6-Essentials 6.12.1。新环境需要能访问 Python 软件包源。在项目根目录执行以下命令，无需改变 PowerShell 执行策略。

```powershell
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
& .\.venv\Scripts\python.exe .\src\main.py
```

## 实现与适用范围

`src/main.py` 负责窗口和会话状态，`src/partition_view.py` 负责分区页与有效选择，`src/mbr.py` 只解析传入的字节和长度。`src/fat32.py` 根据首扇区和已复核分区计算卷布局，`src/volume_view.py` 负责显示结果。`src/directory.py` 规划根目录簇链并解析经复核的目录字节，`src/directory_view.py` 以只读表格模型展示结果。`src/worker.py` 管理后台读取、解析、进度和取消，`src/evidence.py` 使用 Python 标准库以 `rb` 模式按 1 MiB 分块计算摘要。程序核对打开句柄与路径对应的文件标识、大小和纳秒修改时间，并检查实际读取字节数。应用不向镜像或证据目录写入日志、临时文件或结果。

程序只沿根目录自身的簇链寻址，检查该链用到的 FAT 表项，最多读取 65,536 个目录槽。子目录只列出名称，不递归。长名槽保留原值，不拼接长名。暂不解析 GPT、扩展分区链、FSInfo 和备份扇区内容。

`src/recovery.py` 负责连续区间与 FAT 检查，`src/recovery_output.py` 隔离暂存、回读和发布。`RecoveryWorker` 串联顺序复核和内容提取，主窗口核对任务身份后提交。空闲状态不能证明原文件连续分配或内容未被覆盖。原名首字节、删除时间和操作人均不能据此确定。按目录项恢复时仅处理连续簇，不跨过占用簇。

`src/carving.py` 管理候选窗口、签名定位、停止条件和来源。`src/png_fragments.py` 维护片段窗口、边界枚举、精确终点与偏移换算。`src/carving_checks.py` 提供共享的边界及预算检查，`png_validator.py`、`jpeg_validator.py`、`pdf_validator.py` 分别校验三种格式。`CarvingWorker` 在复核过程中接收数据块，`src/carving_output.py` 管理批量发布，`src/carving_view.py` 显示结果。

只读表示本程序以只读方式打开镜像，其他程序仍可写入。此功能无法提供硬件写保护。若内容在读取途中改变又恢复，且检查时没有留下可观察的元数据变化，程序可能无法发现。Match 只表明本次与基准的长度和摘要相同，无法单独证明镜像来源真实或两次读取之间从未发生过修改。
