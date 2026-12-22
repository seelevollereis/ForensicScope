"""Independent T1-T7 acceptance. No imports from the application or Qt."""
import argparse
from contextlib import closing
from pathlib import Path
from statistics import quantiles
import re
import sqlite3
from zipfile import ZipFile
from zlib import crc32

if __package__:
    from . import verify_case_history as history
else:
    import verify_case_history as history

checks = history.checks
safe, read, write, check = checks.safe, checks.read, checks.write, checks.check
PNG = "69e0af9f68f6ff5a61d03bd315ee30d51879938a863f8fda02ac280910ceaf44"
JPEG = "9477aea7aac4adeb1b300042cecf0cdb0c08c645c6b3dae665f6e78aed6c0608"
HASH = {"PNG": PNG, "JPEG": JPEG, "PDF": history.PDF}
FORMATS = ["PNG", "JPEG", "PDF"]
MIX = [[1048573,1050621],[1050638,1059250],[1059279,1108975]]
SPANS = {"contiguous":[[2048,4096]], "ordered":[[2048,3072],[4608,5632]],
         "reversed":[[4608,5632],[2048,3072]]}
EXPECTED = {
    "recover1": ("T2","Match","Extracted",1), "recover2": ("T2","Match","Extracted",1),
    "mixed": ("T3","Match","Completed",3),
    **{"short_"+f:("T3","Match","Completed",0) for f in FORMATS},
    **{k:("T4","Match","Completed",int(k!="damaged")) for k in (*SPANS,"damaged")},
    "occupied": ("T5","Match","Rejected",0), "changed": ("T5","Mismatch","Failed",0),
    "cancel": ("T5","Not verified","Cancelled",0)}


def controls(course, audits):
    """Optional cross-check against the original archives, after both processes exit."""
    a = audits["T2"]
    with ZipFile(course/"assignment1"/"Assignment1_VHD_Experiment_Evidence.zip") as z:
        data = z.read("02_working_image.dd")
        pdf = z.read("original/USB_Test.pdf")
    a.eq("DD reference digest", history.RAW, history.digest(data))
    a.eq("PDF reference digest", history.PDF, history.digest(pdf))

    def number(offset, length):
        return int.from_bytes(data[offset:offset+length],"little")

    start = number(454,4)*512
    sector = number(start+11,2)
    cluster = sector*number(start+13,1)
    fat = start + sector*number(start+14,2)
    stride = sector*number(start+36,4)
    copies = number(start+16,1)
    first = fat+copies*stride
    entry = first+(number(start+44,4)-2)*cluster+32
    c = (number(entry+20,2)<<16)+number(entry+26,2)
    pos = first+(c-2)*cluster
    n = number(entry+28,4)
    a.eq("decoded raw layout", [1048576,512,2,2097184,229,3,2097664,49696],
         [start,cluster,copies,entry,data[entry],c,pos,n])
    a.eq("raw extent vs original",True,data[pos:pos+n]==pdf)
    for i in range(2):
        a.eq(f"FAT {i+1} free",98,sum((number(fat+i*stride+4*k,4)&0x0fffffff)==0 for k in range(3,101)))
    with ZipFile(course/"assignment3"/"Assignment3_Experiment.zip") as z:
        ref = z.read("original.png")
        a = audits["T4"]
        a.eq("PNG reference",PNG,history.digest(ref))
        for name in (*SPANS,"damaged"):
            raw = z.read(name+".dd")
            merged = b"".join(raw[i:j] for i,j in SPANS.get(name,SPANS["reversed"]))
            if name != "damaged":
                a.eq(name+".byte comparison",True,merged==ref)
            else:
                a.eq("damaged.bit_count",1,sum((x^y).bit_count() for x,y in zip(merged,ref)))
                a.eq("damaged.size",len(ref),len(merged))
                p = 8
                while p+12 <= len(merged) and merged[p+4:p+8]!=b"IDAT":
                    p += 12+int.from_bytes(merged[p:p+4],"big")
                end = p+8+int.from_bytes(merged[p:p+4],"big")
                a.eq("independent IDAT CRC",["3BDD3AE2","7A98B0BB"],
                     [merged[end:end+4].hex().upper(), f"{crc32(merged[p+4:end]):08X}"])
    with ZipFile(course/"FileCarving.pptx") as z:
        audits["T3"].eq("JPEG reference",JPEG,history.digest(z.read("docProps/thumbnail.jpeg")))


def sql(folder, meta, a):
    with closing(sqlite3.connect(safe(folder,"case.sqlite3").as_uri()+"?mode=ro",uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        for name, expected in (("application_id",0x46534350),("user_version",1),("quick_check","ok")):
            a.eq(name,expected,db.execute("PRAGMA "+name).fetchone()[0])
        a.eq("foreign key errors",0,len(db.execute("PRAGMA foreign_key_check").fetchall()))
        case, = db.execute("SELECT * FROM cases")
        for key in ("case_id","analyst","reference","description"):
            a.eq("cases."+key,meta[key],case[key])
        tables = []
        for name,key,count in (("images","image_id",12),("runs","run_id",13),("run_records","run_id",13)):
            values = list(db.execute("SELECT * FROM "+name))
            table = {row[key]:dict(row) for row in values}
            a.eq(name+".count",count,len(values))
            a.eq(name+".unique",count,len(table))
            tables.append(table)
        a.eq("Final only",["Final"],sorted({r["history_state"] for r in tables[1].values()}))
        a.eq("image owners",[meta["case_id"]],sorted({r["case_id"] for r in tables[0].values()}))
        return tables


def verify_export(out, folder, item, meta, row, r, name, main):
    tag = item["tag"]
    check(re.fullmatch(r"history_\d{2}",tag),"Invalid tag")
    dest = out/tag
    dest.mkdir()
    a = checks.Audit(tag)
    keys = {k:meta[k] for k in ("case_id","analyst","reference")}
    keys["image_id"] = row["image_id"]
    a.compare("binding",keys,item["binding"])
    a.eq("selected run",r["run_id"],item["run_id"])
    a.eq("historical",True,item["historical"])
    a.eq("no external reads",0,item["export_reopens"])
    a.eq("saved",True,item["saved_run"])
    a.eq("warning",None,item["warning"])
    a.eq("reviewer","Report reviewer",item["input"]["prepared_by"])
    a.eq("selection",[1,11] if name in ("damaged","reversed") else None,item["input"]["selection"])
    eid = item["input"]["export_id"]
    check(re.fullmatch("[0-9a-f]{32}",eid),"Invalid export_id")
    a.eq("location",meta["folder"]+"/exports/export_"+eid,item["export"])
    export = safe(folder,"exports/export_"+eid)
    a.eq("pair",["report.json","summary.pdf"],sorted(p.name for p in export.iterdir()))
    j = read(safe(export,"report.json"))
    a.eq("schema","forensicscope.run-report/1",j["schema_version"])
    a.compare("record",r,j["record"])
    common = checks.independent_values(r,dict(item,binding=keys))
    a.compare("common",common,j["common"])
    actual,pages,notes = checks.pdf_rows(safe(export,"summary.pdf"),dest,a,common)
    checks.compare_rows(a,checks.visible_expected(common),actual)
    write(dest/"comparison.json",dict(name=name,values=a.values,differences=a.differences,
                                      pages=pages,notes=notes))
    main.eq(name+".pdf_json_discrepancies",0,len(a.differences))
    return dict(name=name,run_id=r["run_id"],export_id=eid,pages=len(pages),
                rows=len(actual),checks=len(a.values),differences=len(a.differences))


def scenario(a, name, r, obs, layouts, ref):
    a.eq(name+".test_length",obs["before"]["size"],obs["after"]["size"])
    a.eq(name+".test_digest",obs["before"]["sha256"],obs["after"]["sha256"])
    if name!="cancel":
        history.check_obs(a,name,obs,r,name.startswith("recover"))
    expected = EXPECTED[name][1:]
    a.eq(name+".state",expected,(r["image"]["verification"],r["status"],r["output_count"]))
    a.eq(name+".observed",expected,(obs["verification"],obs["status"],obs["count"]))
    a.eq(name+".output_count",expected[2],len(ref))
    if name.startswith("recover"):
        a.eq(name+".extent",[2097664,2147360],r["outputs"][0]["source_range"])
        a.eq(name+".entry",[2097184,2097216],r["entry"]["range"])
        a.eq(name+".extent_length",49696,r["declared_size"])
        a.eq(name+".clusters",[3,100],[r["first_cluster"],r["last_cluster"]])
        a.eq(name+".free",[(1,98,98),(2,98,98)],[(f["fat"],f["checked"],f["free"]) for f in r["fat_checks"]])
        a.eq(name+".unknown",True,r["entry"]["first_byte_unknown"])
        a.eq(name+".baseline",history.RAW,r["image"]["baseline_sha256"])
    if name=="mixed":
        a.eq("mixed.signatures",3,r["hit_count"])
        a.eq("mixed.ranges",MIX,[o["source_ranges"][0] for o in r["outputs"]])
        a.eq("mixed.types",FORMATS,[o["format"] for o in ref])
        a.eq("mixed.validation",{"Structure checked":1,"Decoded":1,"Parsed":1},r["by_status"])
    if name.startswith("short_"):
        a.eq(name+".format",name[6:],r["candidates"][0]["format"])
        a.eq(name+".truncated",{"Truncated":1},r["by_status"])
    if name in (*SPANS,"damaged"):
        a.eq(name+".without_partition",dict(status="No MBR signature",can_read=False,can_scan=True),layouts[name])
        a.eq(name+".attempts",dict(contiguous=0,ordered=8,reversed=11,damaged=42)[name],
             r["fragments"]["trial_count"])
        if name=="damaged":
            t = r["candidates"][0]["trials"][10]
            a.eq("damaged.trial",[11,SPANS["reversed"],"CRC","IDAT CRC mismatch."],
                 [t[k] for k in ("trial","source_ranges","stage","reason")])
            a.eq("damaged.CRC",["3BDD3AE2","7A98B0BB"],[t["details"][k] for k in ("stored_crc","computed_crc")])
            a.eq("damaged.stages",{"CRC":39,"IDAT":3},r["fragments"]["rejected_by_stage"])
        else:
            a.eq(name+".ranges",SPANS[name],r["outputs"][0]["source_ranges"])
    if name=="occupied":
        a.eq("occupied.cluster",50,r["fat_checks"][1]["first_nonzero"]["cluster"])
    if name=="changed":
        a.eq("changed.baseline",history.RAW,r["image"]["baseline_sha256"])
        a.eq("changed.control",True,r["image"]["sha256"]!=history.RAW)
    if name=="cancel":
        a.eq("cancel.no_hash",None,r["image"]["sha256"])
        a.eq("cancel.partial",True,0<r["image"]["bytes_read"]<r["image"]["size"])
    if name in ("occupied","cancel","changed"):
        a.eq(name+".reason",True,bool(r["reason"] and r["failure_stage"]))
    for out,record in zip(r["outputs"],ref):
        fmt = record["format"]
        ranges = [out["source_range"]] if "source_range" in out else out["source_ranges"]
        a.eq(name+"."+fmt+".identity",True,record["identical"])
        a.eq(name+"."+fmt+".ranges",ranges,record["ranges"])
        a.eq(name+"."+fmt+".length",sum(j-i for i,j in ranges),out["size"])
        a.eq(name+"."+fmt+".digest",[HASH[fmt]]*2,[out["sha256"],record["sha256"]])


def timing(data, a):
    samples = data["samples"]
    a.eq("runs",66,len(samples))
    a.eq("unique",66,len({x["run_id"] for x in samples}))
    a.eq("block",512,data["fragments"]["block"])
    a.eq("bound",64,data["fragments"]["max_blocks"])
    a.eq("reference",PNG,data["reference_sha256"])
    a.eq("formats",FORMATS,data["formats"])
    result = []
    for mib in (8,32,64):
        for layout in ("contiguous","reversed"):
            label = layout+"_"+str(mib)
            group = [x for x in samples if (x["mib"],x["layout"])==(mib,layout)]
            a.eq(label+".rounds",list(range(11)),[x["iteration"] for x in group])
            a.eq(label+".same_image",1,len({x["input_sha256"] for x in group}))
            trials = 11 if layout=="reversed" else 0
            for x in group:
                rid = x["run_id"]
                a.eq(rid+".warmup",x["iteration"]==0,x["warmup"])
                a.eq(rid+".length",mib<<20,x["image_bytes"])
                a.eq(rid+".source",x["input_sha256"],x["after_sha256"])
                a.eq(rid+".outcome",("Match",1,True,PNG),tuple(x[k] for k in
                     ("verification","output_count","three_way_identical","png_sha256")))
                a.eq(rid+".checks",(trials,1,trials+1,SPANS[layout]),tuple(x[k] for k in
                     ("trial_count","continuous_checks","png_checks","source_ranges")))
                ns = sum(x["timings_ns"][k] for k in ("read","locate","collect","validate","join","join_validate"))
                a.eq(rid+".sum",ns,x["scan_ns"])
                a.eq(rid+".throughput",mib*1e9/ns,x["mib_per_second"])
            values = {}
            for key in ("scan_ns","elapsed_ns","mib_per_second","write_ns","output_hash_ns",
                        "image_hash_ns","readback_ns","commit_ns"):
                times = [x[key] if key in x else x["timings_ns"][key[:-3]] for x in group[1:]]
                q = quantiles(times,n=4,method="inclusive")
                a.eq(label+"."+key,dict(zip(("q1","median","q3"),q)),data["summary"][label][key])
                values[key] = q
            result.append(dict(layout=layout,mib=mib,trials=trials,values=values))
    return result


def inspect(root, target, audits):
    def get(name):
        return read(safe(root,name))
    meta = get("case/input.json")
    folder = safe(root,meta["folder"])
    one, two, refs = get("A.json"), get("B.json"), get("bytes.json")
    p,q = get("processes.json")
    a = audits["T1"]
    a.eq("two processes",("A","B",0,0,True),(p["mode"],q["mode"],p["exit_code"],q["exit_code"],p["pid"]!=q["pid"]))
    a.eq("restart",True,history.chronology(p["started"],p["ended"],q["started"],q["ended"]))
    a.eq("case","FS-09",meta["reference"])
    a.eq("folder","case/case_"+meta["case_id"],meta["folder"])
    images, runs, bodies = sql(folder,meta,a)
    rows = one["rows"]
    a.eq("scenarios",list(EXPECTED),[x["name"] for x in rows])
    ids = [x["run_id"] for x in rows]
    a.eq("restart order",ids,[r["run_id"] for r in two["rows"]])
    a.eq("database",sorted(ids),sorted(runs))
    a.eq("unchanged row count",13,two["history_count"])
    a.eq("byte check IDs",sorted(ids),sorted(refs))
    a.eq("same image",rows[0]["image_id"],rows[1]["image_id"])
    a.eq("different directories",True,rows[0]["folder"]!=rows[1]["folder"])
    a.eq("bound histories",13,len(two["reports"]))
    a.eq("export directories",sorted("export_"+e["input"]["export_id"] for e in two["reports"]),
         sorted(p.name for p in safe(folder,"exports").iterdir()))
    a.eq("runs on disk",sorted("run_"+rid for rid in ids),sorted(p.name for p in safe(folder,"runs").iterdir()))
    first = safe(root,rows[0]["folder"])
    inv = {p.name:dict(size=p.stat().st_size,sha256=history.digest(safe(first,p.name).read_bytes()))
           for p in first.iterdir()}
    for n,x in enumerate([*rows,two]):
        a.compare(f"inventory.{n}",inv,x["first_inventory"])
    layouts = one["layouts"]
    layout = layouts["02_working_image.dd"]
    audits["T2"].eq("layout",["Valid MBR","FAT32 layout valid",1048576,512,[2097152,2097664]],
        [layout[k] for k in ("partition","volume","start","cluster","root")])
    overrun = layouts["overrun"]
    audits["T5"].eq("overrun",["Invalid layout","Match",False,10],[overrun[k] for k in
                     ("status","verification","can_read","history_rows")])
    audits["T5"].eq("overrun.source",overrun["before"]["sha256"],overrun["after"]["sha256"])
    audits["T5"].eq("overrun.range",True,"[512, 4608)" in overrun["details"])
    audits["T5"].eq("overrun.no_analysis",False,overrun["image_id"] in [v["image_id"] for v in runs.values()])
    exports = []
    for obs, ui, item in zip(rows,two["rows"],two["reports"]):
        name, rid = obs["name"],obs["run_id"]
        row = runs[rid]
        im = images[row["image_id"]]
        a.eq(name+".image",obs["image_id"],row["image_id"])
        a.eq(name+".restart", [rid,meta["case_id"],obs["image_id"],True],
             [ui[k] for k in ("run_id","case_id","image_id","offline")])
        a.eq(name+".folder",meta["folder"]+"/runs/run_"+rid,obs["folder"])
        r = history.verify_record(a,folder,rid,row,bodies[rid],im,{})
        a.eq(name+".visible",[obs["verification"],obs["status"],str(obs["count"]),rid[:12]],ui["row"][3:])
        if name.startswith("recover"):
            history.compare_ui(a,name,obs,ui,meta,r,bodies[rid]["record_sha256"])
        scenario(audits[EXPECTED[name][0]],name,r,obs,layouts,refs[rid])
        exports.append(verify_export(target,folder,item,meta,row,r,name,audits["T6"]))
    audits["T6"].eq("distinct exports",13,len({e["export_id"] for e in exports}))
    audits["T6"].eq("distinct runs",13,len({e["run_id"] for e in exports}))
    return exports


def main(root, name, course):
    check(re.fullmatch("review(?:_[a-zA-Z0-9]+)*",name),"Bad review name")
    root = root.resolve(strict=True)
    dest = root/name
    dest.mkdir()
    audits = {"T"+str(i):checks.Audit("T"+str(i)) for i in range(1,8)}
    exports = inspect(root,dest,audits)
    if course:
        controls(course.resolve(strict=True),audits)
    stats = timing(read(safe(root,"T7.json")),audits["T7"])
    summary = dict(source_recheck=bool(course),exports=exports,timing=stats,
                   pages=sum(e["pages"] for e in exports),rows=sum(e["rows"] for e in exports),
                   export_checks=sum(e["checks"] for e in exports),groups={})
    for k,a in audits.items():
        check(a.values,k+" was not exercised")
        write(dest/(k+".json"),dict(values=a.values,differences=a.differences))
        summary["groups"][k] = dict(checks=len(a.values),differences=len(a.differences))
        print(k,summary["groups"][k],str(a.differences[:1])[:260])
    write(dest/"summary.json",summary)
    print(len(exports),"reports",summary["pages"],"pages",summary["rows"],"rows")
    return int(any(a.differences for a in audits.values()))


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence-dir",type=Path,required=True)
    parser.add_argument("--review-name",default="review")
    parser.add_argument("--course-root",type=Path)
    opt = parser.parse_args()
    raise SystemExit(main(opt.evidence_dir,opt.review_name,opt.course_root))
