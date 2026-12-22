# ForensicScope system acceptance

This is the reproducibility guide for the seven scenarios in the reviewed requirements. Run commands from the project root on Windows. The main program remains available through `& .\.venv\Scripts\python.exe -B .\src\main.py`.

## Inputs and interpreters

Use the application environment described in README.md. An independent Python interpreter needs pypdf, pypdfium2 and Pillow. The validation environment used Python 3.12.14 with versions 6.21.4, 5.13.0 and 13.0.0 respectively. Set `FORENSICSCOPE_PDF_PYTHON` to that interpreter. Leave Python assertions enabled.

A fresh collection needs these private course materials relative to the project.

- `../../assignment1/Assignment1_VHD_Experiment_Evidence.zip`
- `../../assignment3/Assignment3_Experiment.zip`
- `../../FileCarving.pptx`

The source archive excludes the course materials, recovered files, case database, local machine paths and acceptance evidence. Replaying the evidence archive does not require those three original materials.

## Fresh collection

```powershell
$app = (Resolve-Path -LiteralPath '.\.venv\Scripts\python.exe').Path
$review = $env:FORENSICSCOPE_PDF_PYTHON
$parent = (Resolve-Path -LiteralPath '..').Path
$root = Join-Path $parent ('FS09_' + [guid]::NewGuid().ToString('N'))
$env:QT_QPA_PLATFORM = 'windows'
& $app -B -m tests.capture_system --evidence-dir $root
if ($LASTEXITCODE -ne 0) { throw 'Capture failed. Keep this folder for diagnosis.' }
$timing = & $app -B -m tests.benchmark_png_fragments
if ($LASTEXITCODE -ne 0) { throw 'Benchmark failed.' }
$filename = $timing[-1].Trim()
if ($filename -notmatch '^ForensicScope_Step06_T7_[0-9a-f]{32}\.json$') { throw 'Unexpected benchmark name.' }
Copy-Item -LiteralPath (Join-Path $parent $filename) -Destination (Join-Path $root 'T7.json') -ErrorAction Stop
& $review -B .\tests\verify_system.py --evidence-dir $root --course-root ..\..
if ($LASTEXITCODE -ne 0) { throw 'Review failed. Inspect the differences.' }
```

To check the offscreen backend separately, run the collection with a fresh root and `QT_QPA_PLATFORM` set to `offscreen`. The driver points Windows offscreen Qt at local system fonts when no explicit font directory is configured. A missing PDF text font must cause the export to fail without leaving a published pair.

Process A creates one fresh case. It performs two recoveries of the same directory entry, a mixed-format scan, three truncation checks, four PNG layouts, an allocation rejection, a deliberate mismatch and a controlled mid-read cancellation. An out-of-bounds partition is tested without creating a run. Only temporary copies are changed. After process A exits, the driver compares the published bytes to the original files and ordered source ranges. Temporary images are then removed. Process B opens the same case, discovers the rows from SQLite and exports each one through the application.

The timing program runs independently. Each of six size and layout combinations has one warm-up and ten measured samples. Throughput covers read, locate, collect, validate, join and join_validate. The timing JSON records hashing, output, readback, commit and elapsed time separately. The performance samples are shared between the two UI checks when replaying the supplied evidence.

## Replay from the private evidence archive

Extract the evidence ZIP beside the project. Choose a new review name each time. An existing review is never overwritten. Use a short extraction path on machines with legacy Windows path limits.

```powershell
$review = $env:FORENSICSCOPE_PDF_PYTHON
$root = (Resolve-Path -LiteralPath '..\ForensicScope_Step09_Evidence').Path
foreach ($backend in 'windows','offscreen') {
    $folder = Join-Path $root $backend
    & $review -B .\tests\verify_system.py --evidence-dir $folder --review-name review_repeat
    if ($LASTEXITCODE -ne 0) { throw "Review failed for $backend" }
}
```

The reviewer opens SQLite read-only, checks the independent capture logs against the database and published files, reads visible PDF fields by position, renders each page, and recomputes timing summaries. The saved byte-comparison results can be inspected offline. To also derive selected FAT32 values and IDAT checksums from the original course files, supply `--course-root ..\..` while running the reviewer.

Each review directory includes summary.json, individual T1–T7 check records, per-export comparisons and rendered pages. T1–T7 are system-level checks. Unit-test completion is tracked separately under logs. Keep the evidence archive private.
