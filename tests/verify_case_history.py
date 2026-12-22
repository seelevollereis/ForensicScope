"""Offline review of closed case databases, capture logs and bound reports. No app imports."""
import argparse
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import platform
import re
import sqlite3
from contextlib import closing
import sys

if __package__:
    from . import verify_run_report as checks
else:
    import verify_run_report as checks

read, safe, write = checks.read, checks.safe, checks.write
Audit, check = checks.Audit, checks.check
CODES = [f"H{i:02}" for i in range(1, 11)]
# Expected (registered images, completed records, unresolved reservations).
COUNTS = {"H01": (3, 3, 0), "H02": (1, 2, 0), "H04": (1, 0, 0),
          "H05": (4, 4, 0), "H06": (6, 6, 0), "H07": (1, 1, 1),
          "H09": (2, 2, 52), "crash": (1, 0, 1)}
REPORTS = {"H02": ("O", ["O_1", "O_2"]), "H05": ("scans", ["damaged"]),
           "H06": ("samples", ["manifest"]), "H08": ("reports", ["current", "mismatch", "previous"])}
RAW = "ae84d39de8977bd80de09b84f84a536dcbdf2652fbf8e8e12f7330db66436ca9"
PDF = "25dcf3fd421a6cfb18b3886b3703c861c5a9ed5c7bf0c4fa084d0460e91bf8c1"
RANGES = [[4608, 5632], [2048, 3072]]


def digest(data):
    return sha256(data).hexdigest()


def body_check(a, label, body, expected):
    a.eq(label+".body.sha256", expected, digest(body))


def chronology(*dates):
    times = [datetime.fromisoformat(d) for d in dates]
    return all(t.utcoffset() is not None for t in times) and times == sorted(times)


def check_obs(a, label, obs, r, fixed=False):
    image = r["image"]
    for when in ("before", "after"):
        v = obs.get(when)
        a.eq(label+"."+when+".present", True, isinstance(v, dict))
        if v is None:
            return
        a.eq(label+"."+when+".size", 67108864 if fixed else image["size_read"], v["size"])
        a.eq(label+"."+when+".sha256", RAW if fixed else image["sha256"], v["sha256"])
    a.eq(label+".observation_order", True, chronology(
        obs["before"]["start"], obs["before"]["end"], obs["click"], r["started_utc"],
        r["ended_utc"], obs["complete"], obs["after"]["start"], obs["after"]["end"]))


def compare_ui(a, label, obs, row, meta, r, dbhash):
    rid = r["run_id"]
    d = row["detail"]
    a.eq(label+".run_id", rid, row["run_id"])
    a.eq(label+".image_id", obs["image_id"], row["image_id"])
    a.eq(label+".case_id", meta["case_id"], row["case_id"])
    a.eq(label+".verification", "Match", row["verification"])
    a.eq(label+".status", "Extracted", row["status"])
    a.eq(label+".row", [r["started_utc"][:19].replace("T", " "), "02_working_image.dd",
                        "F4 · FAT32", "Match", "Extracted", "1", rid[:12]], row["row"])
    a.eq(label+".detail", obs["detail"], d)
    for part in [rid, meta["case_id"], obs["image_id"], RAW, PDF, dbhash, "?SB_TEST.PDF",
                 "98/98 free", "[2097664, 2147360)", "49,696", r["outputs"][0]["name"]]:
        a.eq(label+".detail contains "+part, True, part in d)


def verify_record(a, folder, rid, row, blob, im, sample):
    check(re.fullmatch("[a-f0-9]{32}", rid), "bad run_id")
    body = blob["record_utf8"]
    body_check(a, rid, body, blob["record_sha256"])
    actual = json.loads(body.decode("utf-8"), object_pairs_hook=checks.unique)
    memory = sample.get("test") in ("setup", "manifest")
    relative = None if memory else "runs/run_"+rid
    source = (safe(folder.parent, sample["test"]+"_memory.json") if memory
              else safe(folder, relative+"/run.json"))
    r = read(source)
    a.eq(rid+".source_id", rid, r["run_id"])
    # The canonical form distinguishes 1, 1.0 and true and preserves every list position.
    a.eq(rid+".typed_content", checks.fingerprint(r), checks.fingerprint(actual))
    if len(body) < 500000 or a.differences:
        a.compare(rid+".record", r, actual)
    else:
        # Compare every leaf of large records, storing only differences and leaf count.
        large = Audit(rid)
        large.compare(rid+".record", r, actual)
        a.eq(rid+".fields_checked", True, len(large.values) > 0)
        a.eq(rid+".different_fields", 0, len(large.differences))
        a.differences.extend(large.differences)
    image = r["image"]
    a.eq(rid+".name", image["name"], PureWindowsPath(im["selected_path"]).name)
    for key in ("baseline_sha256", "size"):
        a.eq(rid+"."+key, image[key], im[key])
    if sample:
        a.eq(rid+".original_sha256", sample["source_sha256"], im["baseline_sha256"])
    expected = {k:r[k] for k in ("started_utc", "ended_utc", "status", "reason",
                                  "failure_stage", "output_count")}
    expected.update(method=r.get("method", "F4 FAT32 deleted-file recovery"),
                    source="Memory only" if memory else "Saved run", folder=relative,
                    warning=sample.get("warning"), verification=image["verification"])
    for k, v in expected.items():
        a.eq(rid+".column."+k, v, row[k])
    a.eq(rid+".outputs", r["output_count"], len(r["outputs"]))
    if not memory:
        names = ["run.json"]+[o["name"] for o in r["outputs"]]
        a.eq(rid+".files", sorted(names), sorted(f.name for f in source.parent.iterdir()))
        for o in r["outputs"]:
            data = safe(source.parent, o["name"]).read_bytes()
            a.eq(rid+"."+o["name"]+".size", o["size"], len(data))
            a.eq(rid+"."+o["name"]+".sha256", o["sha256"], digest(data))
    return r


def database(root, code, a, index):
    base = safe(root, "H07/crash" if code == "crash" else code)
    if code == "crash":
        folder, = base.glob("case_*")
        meta = {"reference": "Crash fixture", "analyst": "Synthetic"}
    else:
        meta = read(safe(base, "input.json"))
        folder = safe(base, "case_"+meta["case_id"])
        a.eq(code+".folder", folder.relative_to(root).as_posix(), meta["folder"])
    path = safe(base, folder.name+"/case.sqlite3")
    a.eq(code+".sidecars", [], [p.name for p in folder.glob("case.sqlite3-*")])
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        for k, v in (("application_id",0x46534350), ("user_version",1), ("quick_check","ok")):
            a.eq(code+"."+k, v, db.execute("PRAGMA "+k).fetchone()[0])
        a.eq(code+".foreign_key_issues", 0, len(db.execute("PRAGMA foreign_key_check").fetchall()))
        a.eq(code+".tables", ["cases","images","run_records","runs"], [x[0] for x in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")])
        case, = list(db.execute("SELECT * FROM cases"))
        a.eq(code+".slot", 1, case["slot"])
        for k in meta.keys()-{"folder"}:
            a.eq(code+".case."+k, meta[k], case[k])
        def table(name, key):
            rows = [dict(x) for x in db.execute("SELECT * FROM "+name)]
            result = {x[key]:x for x in rows}
            a.eq(code+".unique."+name, len(rows), len(result))
            return result
        images = table("images","image_id")
        runs = table("runs","run_id")
        bodies = table("run_records","run_id")
    for im in images.values():
        a.eq(im["image_id"]+".case", case["case_id"], im["case_id"])
    final = {rid for rid, row in runs.items() if row["history_state"]=="Final"}
    a.eq(code+".linked_bodies", sorted(final), sorted(bodies))
    a.eq(code+".counts", COUNTS[code], (len(images), len(final), len(runs)-len(final)))
    records, samples = {}, {}
    if code in ("H06","H09"):
        samples = {s["run_id"]:s for s in read(safe(base,"samples.json"))["records"]}
        a.eq(code+".sample_ids", sorted(final), sorted(samples))
    for rid, row in runs.items():
        im = images[row["image_id"]]
        if rid not in final:
            a.eq(rid+".state", "Pending", row["history_state"])
            for field in ("verification","method","status","output_count","source","ended_utc",
                          "folder","failure_stage","reason","warning"):
                a.eq(rid+"."+field, None, row[field])
            continue
        records[rid] = verify_record(a, folder, rid, row, bodies[rid], im, samples.get(rid,{}))
    if code != "crash":
        a.eq(code+".input", code+"/input.json", index[code]["input"])
        declared = index[code]["runs"]
        a.eq(code+".declared_ids", sorted(final), sorted(x["run_id"] for x in declared))
        for item in declared:
            rid = item["run_id"]
            r = records[rid]
            a.eq(rid+".index_source", checks.fingerprint(r), checks.fingerprint(read(safe(root,item["record"]))))
            for k in ("status","output_count","verification","image"):
                v = r["image"]["name"] if k=="image" else r["image"][k] if k=="verification" else r[k]
                a.eq(rid+".index."+k, v, item[k])
    return dict(meta=meta, images=images, runs=runs, records=records, bodies=bodies, folder=folder)

def t1(root, data, a, processes, negative):
    def captured(name):
        return read(safe(root, "H02/"+name+".json"))
    original, restart, offline = captured("A"), captured("B"), captured("O")
    byte_checks = captured("bytes")
    a.eq("process_order", list("ABOXK"), [x["mode"] for x in processes])
    for i, p in enumerate(processes):
        mode = p["mode"]
        a.compare("process."+mode, p, read(safe(root, "processes/"+mode+".json")))
        a.eq(mode+".exit", 17 if mode=="K" else 0, p["exit_code"])
        a.eq(mode+".entry", ["-B","-m","tests.capture_case_history","--child",mode], p["command"][1:6])
        for stream in ("err","out"):
            safe(root, "processes/"+mode+"."+stream+".txt")
        if i:
            a.eq(mode+".after_previous_exit", True, chronology(processes[i-1]["ended"], p["started"]))
    a.eq("independent_processes", 3, len({p["pid"] for p in processes[:3]}))
    for name, items in (("runs",original),("restart",restart["rows"]),("offline",offline["rows"]),
                        ("bytes",byte_checks)):
        a.eq(name+".count", 2, len(items))
    a.eq("unique_run_ids", 2, len({o["run_id"] for o in original}))
    a.eq("unique_folders", 2, len({o["folder"] for o in original}))
    a.eq("same_image", 1, len({o["image_id"] for o in original}))
    a.eq("separate_reads", True, chronology(processes[0]["started"],original[0]["before"]["start"],
        original[0]["after"]["end"],original[1]["before"]["start"],original[1]["after"]["end"],
        processes[0]["ended"]))
    first = safe(root, original[0]["folder"])
    inventory = {p.name:dict(size=p.stat().st_size,sha256=digest(safe(first,p.name).read_bytes()))
                 for p in first.iterdir()}
    for n, snapshot in enumerate([*original,restart]):
        a.compare("first_inventory."+str(n),inventory,snapshot["first_inventory"])
    for i, obs in enumerate(original):
        rid = obs["run_id"]
        r = data["records"][rid]
        row = data["runs"][rid]
        b = data["bodies"][rid]
        a.eq(rid+".folder",data["meta"]["folder"]+"/"+row["folder"],obs["folder"])
        a.eq(rid+".image_id",row["image_id"],obs["image_id"])
        a.eq(rid+".baseline",RAW,r["image"]["baseline_sha256"])
        a.eq(rid+".worker",RAW,r["image"]["sha256"])
        a.eq(rid+".worker_length",67108864,r["image"]["bytes_read"])
        a.eq(rid+".result",["Match","Extracted",1],[row["verification"],row["status"],row["output_count"]])
        check_obs(a,rid,obs,r,True)
        for mode, source in (("B",restart),("O",offline)):
            compare_ui(a, mode+"."+rid, obs, source["rows"][i], data["meta"], r, b["record_sha256"])
            safe(root,f"H02/{mode}_{i+1}_history.png")
        safe(root, f"H02/A_recovery_{i+1}.png")
        out, = r["outputs"]
        a.compare(rid+".reference", dict(run_id=rid,source_range=[2097664,2147360],size=49696,
                    sha256=PDF,reference_sha256=PDF,identical=True),byte_checks[i])
        for k in ("size","sha256","source_range"):
            a.eq(rid+".bytes."+k,byte_checks[i][k],out[k])
    altered = deepcopy(restart["rows"])
    altered[0]["run_id"], altered[1]["run_id"] = altered[1]["run_id"], altered[0]["run_id"]
    for i, obs in enumerate(original):
        rid = obs["run_id"]
        compare_ui(negative, "swapped"+str(i), obs, altered[i], data["meta"],
                   data["records"][rid], data["bodies"][rid]["record_sha256"])
    changed = deepcopy(original[0])
    changed.pop("after")
    rid = changed["run_id"]
    check_obs(negative,"deleted",changed,data["records"][rid],True)
    body = data["bodies"][rid]
    damaged = bytearray(body["record_utf8"])
    damaged[len(damaged)//2] ^= 1
    body_check(negative,"modified",damaged,body["record_sha256"])
    a.eq("negative_controls",["swapped0.run_id","swapped1.run_id","deleted.after.present",
                               "modified.body.sha256"],[v["field"] for v in negative.differences])
    return [x["run_id"] for x in original]


def other_cases(root, groups, audits):
    get = lambda name: read(safe(root,name+".json"))
    a, c = audits["H01"], groups["H01"]
    a.eq("analyst","分析员 李",c["meta"]["analyst"])
    a.eq("long_description", "A long description. "*100+"END",c["meta"]["description"])
    a.eq("reference","教学 & Test "+"ABC"*30,c["meta"]["reference"])
    a = audits["H03"]
    obs = get("H03/observations")
    old, revised, moved = [c["images"][key] for key in obs["ids"]]
    a.eq("separate_ids",3,len(set(obs["ids"])))
    a.eq("same_path",old["selected_path"],revised["selected_path"])
    a.eq("changed_baseline",True,old["baseline_sha256"]!=revised["baseline_sha256"])
    a.eq("new_path",True,revised["resolved_path"]!=moved["resolved_path"])
    a.eq("same_name",PureWindowsPath(old["selected_path"]).name,PureWindowsPath(moved["selected_path"]).name)
    a.eq("new_hash",revised["baseline_sha256"],moved["baseline_sha256"])
    for which, im, expected in (("change",old,["Mismatch","Failed",0]),
                                ("success",moved,["Match","Completed",1])):
        o = obs[which]
        row = c["runs"][o["run_id"]]
        r = c["records"][o["run_id"]]
        a.eq(which+".binding",im["image_id"],row["image_id"])
        a.eq(which+".result",expected,[row["verification"],row["status"],row["output_count"]])
        a.eq(which+".read",revised["baseline_sha256"],r["image"]["sha256"])
        check_obs(a,which,o,r)
    a = audits["H04"]
    other = groups["H04"]
    im, = other["images"].values()
    a.eq("same_reference",c["meta"]["reference"],other["meta"]["reference"])
    a.eq("different_case",True,c["meta"]["case_id"]!=other["meta"]["case_id"])
    a.eq("same_image",moved["resolved_path"],im["resolved_path"])
    a.eq("different_id",True,moved["image_id"]!=im["image_id"])
    a.compare("isolation",dict(first=c["meta"]["case_id"],second=other["meta"]["case_id"],
                              image=im["image_id"],empty=True),get("H04/isolation"))
    a = audits["H05"]
    scans = get("H05/scans")["checks"]
    a.eq("scan_count",4,len(scans))
    for o, (name, status, count) in zip(scans, (("occupied","Rejected",0), ("zeros","Completed",0),
                                  ("reversed","Completed",1), ("damaged","Completed",0))):
        r = groups["H05"]["records"][o["run_id"]]
        check_obs(a,name,o,r)
        a.eq(name+".result",[name+".dd","Match",status,count],
             [r["image"]["name"],r["image"]["verification"],r["status"],r["output_count"]])
        if name=="occupied":
            a.eq("FAT 2 cluster",50,r["fat_checks"][1]["first_nonzero"]["cluster"])
        if name=="zeros":
            a.eq("zero_hits",0,r["hit_count"])
        if name=="reversed":
            a.eq("ordered_ranges",RANGES,r["outputs"][0]["source_ranges"])
            a.eq("recovered_length",2048,r["outputs"][0]["size"])
        if name=="damaged":
            a.eq("attempts",42,r["fragments"]["trial_count"])
            a.eq("stages",{"CRC":39,"IDAT":3},r["fragments"]["rejected_by_stage"])
            trial = r["candidates"][0]["trials"][10]
            a.eq("trial_11",[11,RANGES,"CRC","IDAT CRC mismatch."],
                 [trial[k] for k in ("trial","source_ranges","stage","reason")])
            a.eq("crc_disagrees",True,trial["details"]["stored_crc"]!=trial["details"]["computed_crc"])
    for code, names in (("H06",["plan","read","cancel","limit","setup","manifest"]),
                        ("H09",["files","trials"])):
        a, group = audits[code], groups[code]
        samples = get(code+"/samples")
        a.eq("samples",names,[s["test"] for s in samples["records"]])
        a.eq("displayed",sorted(group["records"]),sorted(s["run_id"] for s in samples["displayed"]))
        for item in samples["displayed"]:
            rid = item["run_id"]
            r = group["records"][rid]
            name = r["image"]["name"][:-3]
            expected = checks.EXPECTED[("E07_" if code=="H06" else "E09_")+name]
            a.eq(name+".result",expected,(r["image"]["verification"],r["status"],r["output_count"]))
            a.eq(name+".ui",[expected[0],expected[1],str(expected[2]),rid[:12]],item["row"][3:])
            a.eq(name+".selected",True,rid in item["detail"])
            if name in ("setup","manifest"):
                a.eq(name+".source",True,"Memory only" in item["detail"])
                a.eq(name+".warning",True,group["runs"][rid]["warning"] in item["detail"])
            if name=="files":
                a.eq("last_file",129,r["outputs"][-1]["candidate_id"])
                a.eq("last_displayed",True,r["outputs"][-1]["sha256"] in item["detail"])
            if name=="trials":
                a.eq("total_trials",16384,sum(len(x["trials"]) for x in r["candidates"]))
    a, group = audits["H07"], groups["H07"]
    errors = get("H07/faults")
    rid = errors["retry_id"]
    folder = safe(group["folder"],"runs/run_"+rid)
    a.eq("unchanged_files",errors["inventory"],{p.name:digest(safe(folder,p.name).read_bytes())
          for p in folder.iterdir()})
    a.eq("commit_acknowledged",True,errors["ack_recovered"])
    for key, token in (("lock","locked"),("rollback","authorized"),("duplicate","UNIQUE")):
        a.eq(key,True,token in errors[key])
    pending, = [r for r in group["runs"].values() if r["history_state"]=="Pending"]
    a.eq("start_failure","Cannot start",pending["history_note"])
    crash, = groups["crash"]["runs"].values()
    reopened, = get("H07/reopened")
    for field in ("run_id","image_id","started_utc","history_state","output_count","status"):
        a.eq("crash."+field,crash[field],reopened[field])
    a, info = audits["H08"], get("H08/reports")
    a.eq("cancellation",["cancel","stale"],info["unchanged"])
    a.eq("latest_run_is_separate",sorted(c["records"]),sorted(
         [info["latest"],obs["change"]["run_id"],obs["success"]["run_id"]]))
    a, faults = audits["H09"], get("H09/faults")
    for key in ("unchanged","missing_output_preserved","unsafe","digest","version"):
        a.eq(key,True,bool(faults[key]))
    a.eq("pages",[50,4],faults["pages"])
    a, faults = audits["H10"], get("H10/faults")
    for key in ("source","child","run","export","pending","second_writer","replaced","reopened"):
        a.eq(key,True,bool(faults[key]))
    alias = faults["alias"]
    if not alias["tested"]:
        a.eq("simulated_rejection",True,"evidence directory" in faults["simulated"])
        return [alias["reason"]]
    a.eq("alias",True,bool(alias["message"]))
    return []

def reports(root, target, groups, audits):
    results = []
    for code, (file, tags) in REPORTS.items():
        a = audits[code]
        group = groups["H01" if code=="H08" else code]
        items = read(safe(root,code+"/"+file+".json"))["reports"]
        a.eq(code+".reports",tags,[i["tag"] for i in items])
        observed = read(safe(root,"H03/observations.json"))
        known = {"mismatch":observed["change"]["run_id"],"current":observed["success"]["run_id"],
                 "previous":observed["success"]["run_id"]}
        known.update({"O_"+str(j):o["run_id"] for j,o in enumerate(read(safe(root,"H02/A.json")),1)})
        for item in items:
            tag, rid = item["tag"], item["run_id"]
            row, r = group["runs"][rid], group["records"][rid]
            meta = group["meta"]
            if tag in known:
                a.eq(tag+".selected_id",known[tag],rid)
            else:
                a.eq(tag+".image",tag+".dd",r["image"]["name"])
            binding = {k:meta[k] for k in ("reference","case_id","analyst")}
            binding["image_id"] = row["image_id"]
            a.compare(tag+".bound",binding,item["binding"])
            a.eq(tag+".saved",row["folder"] is not None,item["saved_run"])
            a.eq(tag+".warning",row["warning"],item["warning"])
            a.eq(tag+".historical",tag!="current",item["historical"])
            a.eq(tag+".files_reopened",0,item["export_reopens"])
            user = item["input"]
            a.eq(tag+".author","Report reviewer",user["prepared_by"])
            a.eq(tag+".trial",[1,11] if tag=="damaged" else None,user["selection"])
            a.eq(tag+".case",meta["reference"],user["reference"])
            eid = user["export_id"]
            check(re.fullmatch("[a-f0-9]{32}",eid),"Bad export ID")
            a.eq(tag+".path",meta["folder"]+"/exports/export_"+eid,item["export"])
            export = safe(group["folder"],"exports/export_"+eid)
            a.eq(tag+".files",["report.json","summary.pdf"],sorted(p.name for p in export.iterdir()))
            report = read(safe(export,"report.json"))
            a.eq(tag+".schema","forensicscope.run-report/1",report["schema_version"])
            a.compare(tag+".raw",r,report["record"])
            common = checks.independent_values(r,dict(item,binding=binding))
            a.compare(tag+".common",common,report["common"])
            dest = target/code/tag
            dest.mkdir()
            pdf_audit = Audit(tag)
            rendered, pages, notes = checks.pdf_rows(safe(export,"summary.pdf"),dest,pdf_audit,common)
            checks.compare_rows(pdf_audit,checks.visible_expected(common),rendered)
            for field in pdf_audit.values:
                a.eq(tag+"."+field["field"],field["expected"],field["actual"])
            write(dest/"pages.json",dict(pages=pages,notes=notes))
            results.append(dict(code=code,tag=tag,run_id=rid,export_id=eid,pages=len(pages),
                                rows=len(rendered),export=item["export"],differences=len(pdf_audit.differences)))
    check(len({e["export_id"] for e in results})==7,"Expected seven distinct exports")
    for group in groups.values():
        if "folder" in group["meta"]:
            base = safe(group["folder"],"exports")
            expected = sorted(e["export"].split("/")[-1] for e in results
                              if e["export"].startswith(group["meta"]["folder"]+"/"))
            audits["H08"].eq(group["meta"]["folder"]+".exports",expected,sorted(p.name for p in base.iterdir()))
    return results


def main(root, review_name):
    check(re.fullmatch("review(?:_[a-zA-Z0-9]+)*",review_name),"Unsafe review name")
    root = root.resolve(strict=True)
    target = root/review_name
    target.mkdir()
    audits = {k:Audit(k) for k in CODES}
    negative = Audit("isolated copies")
    summary = dict(python=platform.python_version(),sqlite=sqlite3.sqlite_version,
                   packages={name:checks.importlib.metadata.version(name) for name in ("pypdf","pypdfium2","Pillow")},
                   T1="Incomplete",bound_reports="Incomplete",cases={},not_run=[],exports=[],outcome="Incomplete",
                   regression="See separate command logs. Independent of this review.")
    index = {}
    try:
        manifest = read(safe(root,"cases.json"))
        check([x["case"] for x in manifest["cases"]]==CODES,"Missing or duplicate test groups")
        for entry in manifest["cases"]:
            code = entry["case"]
            index[code] = entry
            (target/code).mkdir()
            a = audits[code]
            a.eq(code+".path",code,entry["path"])
            base = safe(root,code)
            check(entry["evidence"],"Empty group "+code)
            for name in entry["evidence"]:
                p = safe(root,name)
                check(p.is_relative_to(base) and p.is_file(),"Bad evidence path")
            a.eq(code+".evidence",entry["evidence"],sorted(
                p.relative_to(root).as_posix() for p in base.rglob("*") if p.is_file()))
        groups = {k:database(root,k,audits["H07" if k=="crash" else k],index) for k in COUNTS}
        summary["runs"] = t1(root,groups["H02"],audits["H02"],manifest["processes"],negative)
        summary["T1"] = "Failed" if audits["H02"].differences else "Passed"
        summary["not_run"] = other_cases(root,groups,audits)
        audits["H10"].eq("not_run",summary["not_run"],index["H10"]["not_run"])
        summary["exports"] = reports(root,target,groups,audits)
        summary["bound_reports"] = ("Failed" if any(audits[k].differences for k in REPORTS) else "Passed")
        summary["outcome"] = "Failed" if any(a.differences for a in audits.values()) else "Checked"
    except Exception as exc:
        summary["error"] = f"{type(exc).__name__}: {exc}"
        import traceback
        traceback.print_exc()
    write(target/"controls.json",dict(expected_rejections=negative.differences))
    for code, a in audits.items():
        complete = summary["outcome"]!="Incomplete" and bool(a.values)
        state = "Incomplete" if not complete else "Failed" if a.differences else "Checked"
        if code=="H10" and summary["not_run"] and state=="Checked":
            state = "Partial - real link unavailable"
        item = dict(checks=len(a.values),differences=len(a.differences),state=state)
        summary["cases"][code] = item
        folder = target/code
        folder.mkdir(exist_ok=True)
        write(folder/"comparison.json",dict(**item,source=index.get(code,{}).get("evidence",[]),
              values=a.values,errors=a.differences))
        print(code,item,str(a.differences[:1])[:190])
    summary.update(checks=sum(len(a.values) for a in audits.values()),
                   differences=sum(len(a.differences) for a in audits.values()),
                   pages=sum(x["pages"] for x in summary["exports"]))
    if (root/"regression.json").is_file():
        summary["regression"] = read(safe(root,"regression.json"))
    write(target/"summary.json",summary)
    print(summary["outcome"],summary["T1"],summary["bound_reports"],summary["pages"],"pages")
    return int(summary["outcome"]!="Checked" or not all(a.values for a in audits.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence-dir",type=Path,required=True)
    parser.add_argument("--review-name",default="review")
    args = parser.parse_args()
    sys.exit(main(args.evidence_dir,args.review_name))
