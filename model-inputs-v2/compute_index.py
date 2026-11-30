#!/usr/bin/env python3
"""Compute the predeclared CPU-component Regtest index; never predict Mainnet time."""
import argparse,hashlib,json,math,statistics
from pathlib import Path
SOURCE="59fe3c1b439391c912b42685632457d3222e4f34a5ea905cbd47f8b7d1585d00"
KERNELS=("scalar","cache64k")

def require(test,message):
    if not test:raise ValueError(message)

def finite(value):
    require(type(value) in (int,float) and math.isfinite(value),"Non-finite timing/counter")
    return float(value)

def calibration(host):
    c=host["calibration"];b=c["build"]
    require(b["source_sha256"]==SOURCE and b["compiler_core_version"]=="19.1.7", "Wrong frozen kernel or compiler core")
    require(b.get("calibration_build_qualified",b.get("build",{}).get("calibration_build_qualified")) is True,"Unqualified calibration build")
    data={k:[] for k in KERNELS};phase={};checks={}
    for when in ("pre","post"):
        item=c[when];raw=item["result"]
        require(item["observed_binary_sha256"]==b["binary_sha256"],"Native calibration binary differs from build pin")
        require(raw["protocol"]=="r14-hwcal-v1" and raw["kat"]=="passed" and raw["streams"]==2 and raw["iterations_per_stream"]==33554432 and raw["repetitions"]==5 and raw["timed_io"] is False,"Wrong calibration workload or KAT")
        rows=raw["results"];require(len(rows)==20,"Expected every fixed calibration record")
        seen={};ordered=[]
        for row in rows:
            key=(row["trial"],row["kernel"],row["mode"]);require(key not in seen,"Duplicate calibration record")
            require(row["trial"] in range(5) and row["kernel"] in KERNELS and row["mode"] in ("serial","parallel2"),"Unknown calibration record")
            require(finite(row["seconds"])>0,"Nonpositive calibration timing")
            require(len(row["checksums"])==2 and all(isinstance(x,str) and len(x)==16 for x in row["checksums"]),"Invalid calibration checksum")
            seen[key]=row;ordered.append(key)
        schedule=[];modes=[("scalar","serial"),("cache64k","serial"),("scalar","parallel2"),("cache64k","parallel2")]
        for trial in range(5):
            for order in range(4):
                k,m=modes[(trial+order)%4];schedule.append((trial,k,m))
        require(ordered==schedule,"Calibration execution order differs")
        phase[when]={}
        for k in KERNELS:
            vals=[]
            for trial in range(5):
                serial=seen[(trial,k,"serial")];parallel=seen[(trial,k,"parallel2")]
                require(serial["checksums"]==parallel["checksums"],"Serial/parallel kernel output differs")
                checksum_key=(trial,k)
                require(checksum_key not in checks or checks[checksum_key]==serial["checksums"],"Pre/post deterministic outputs differ")
                checks[checksum_key]=serial["checksums"];vals.append(serial["seconds"])
            data[k].extend(vals);phase[when][k]=statistics.median(vals)
    drift={k:max(phase["pre"][k],phase["post"][k])/min(phase["pre"][k],phase["post"][k]) for k in KERNELS}
    require(all(x<=1.20 for x in drift.values()),"Pre/post calibration median drift exceeds20%")
    return {"samples":data,"phase_medians":phase,"drift_ratios":drift,"checksums":checks}

def factors(reference,target):
    n=calibration(reference);t=calibration(target)
    require(n["checksums"]==t["checksums"],"Cross-host deterministic kernel outputs differ")
    ratios={k:statistics.median(n["samples"][k])/statistics.median(t["samples"][k]) for k in KERNELS}
    agreement=max(ratios.values())/min(ratios.values());require(agreement<=1.20,"Two serial-kernel factors disagree by more than20%")
    point=math.sqrt(ratios["scalar"]*ratios["cache64k"])
    lower=math.sqrt(math.prod(min(n["samples"][k])/max(t["samples"][k]) for k in KERNELS))
    upper=math.sqrt(math.prod(max(n["samples"][k])/min(t["samples"][k]) for k in KERNELS))
    return {"point":point,"interval":[lower,upper],"kernel_ratios":ratios,"agreement_ratio":agreement,
        "reference_pre_post":n["phase_medians"],"target_pre_post":t["phase_medians"],
        "reference_drift":n["drift_ratios"],"target_drift":t["drift_ratios"]}

def case_times(c):
    require(c["status"]=="passed" and c.get("profiled",False) is False and c.get("scored",True) is True,"Unqualified or profiled synchronization case")
    o=c.get("observations",c.get("timing",{}));start=finite(o["first_rpc"]["seconds_since_launch"]);end=finite(o["endpoint"]["seconds_since_launch"])
    require(0<=start<end,"Invalid firstRPC/endpoint interval")
    endpoint=o["endpoint"];require(endpoint["blocks"]==endpoint["headers"]==100000 and endpoint["initialblockdownload"] is False,"Wrong synchronization endpoint")
    require(endpoint["bestblockhash"]=="7ce4e878bade0534f53339c5be61cc511807b72d3701c9c363e7a7072151688b" and endpoint["chainwork"]=="0000000000000000000000000000000000000000000000000000000000030d42","Wrong pinned tip or work")
    require(c["two_header_passes_verified"] is True and c["verifychain"]["level"]==4 and c["verifychain"]["blocks"]==100000,"Missing PRESYNC/VerifyDB qualification")
    require(c["utxo"]["hash_serialized_3"]=="0be481090de425b71184f78a5f45dbc99d266891343b43ad8036a5712173d02f","Wrong UTXO commitment")
    require(c.get("clean_stop",False) is True or (len(c.get("cleanup",{}))==2 and all(x["rpc_ack"] and not x["forced"] and x["reaped"] and x["returncode"]==0 and x["clean_shutdown"] and not x["errors"] for x in c["cleanup"].values())),"Unqualified clean shutdown")
    return start,end-start,end

def user_component(c,post):
    u=c["message_handler_user_cpu"];require(u["status"]=="qualified","Missing qualified per-thread USER CPU interval")
    require(u["source"] in ("matched-firstRPC-thread","birth-after-firstRPC"),"Unknown thread interval proof")
    identity=u["identity"];require(identity["pid"]>0 and identity["unique_tid"] and identity["process_start_identity"] and identity["counter_unit"],"Missing owned process/thread identity")
    require(u.get("thread_name",identity.get("thread_name"))=="b-msghand","Wrong critical thread")
    require(identity["pid"]==c["cleanup"]["receiver"]["pid"],"CPU counter is not from this case receiver")
    require(identity["counter_unit"] in ("ns","100ns","clock-ticks"),"Unknown CPU counter unit")
    point=finite(u["user_cpu_seconds"]);lo,hi=map(finite,u["user_cpu_interval_seconds"])
    require(0<=lo<=point<=hi and lo<=post,"USER CPU interval inconsistent with elapsed interval")
    # A single thread cannot consume more USER CPU than elapsed postRPC time.
    hi=min(hi,post);point=min(point,post);require(lo<=point<=hi,"Empty physically bounded CPU interval")
    return point,lo,hi

def compute(reference,target):
    require(len(reference["cases"])==len(target["cases"])==4,"Exactly four fixed synchronization cases required")
    for host in (reference,target):
        stamps=[x.get("observations",x.get("timing",{}))["endpoint"]["observed_utc_ns"] for x in host["cases"]]
        require(len(set(stamps))==4 and stamps==sorted(stamps),"Reference/target cases must be four distinct chronological trials")
    ref=[case_times(x) for x in reference["cases"]];sn=statistics.median(x[0] for x in ref);pn=statistics.median(x[1] for x in ref)
    require(sn<17*3600,"Reference startup exceeds nominal anchor")
    factor=factors(reference,target);f=factor["point"];fl,fh=factor["interval"];rows=[]
    for c in target["cases"]:
        startup,post,total=case_times(c);u,ul,uh=user_component(c,post)
        adjusted=post+u*(f-1);corners=[post+v*(scale-1) for v in (ul,uh) for scale in (fl,fh)]
        low=startup/3600+(17-max(x[0] for x in ref)/3600)*min(corners)/max(x[1] for x in ref)
        high=startup/3600+(17-min(x[0] for x in ref)/3600)*max(corners)/min(x[1] for x in ref)
        index=startup/3600+(17-sn/3600)*adjusted/pn
        rows.append({"case":c.get("case"),"raw_process_to_IBD_seconds":total,"startup_seconds":startup,"raw_postRPC_seconds":post,
            "message_handler_USER_seconds":u,"message_handler_USER_interval":[ul,uh],"adjusted_postRPC_seconds":adjusted,
            "index_hours":index,"observed_sensitivity_hours":[low,high],"raw_total_ratio_index_hours":17*total/statistics.median(x[2] for x in ref)})
    median_index=statistics.median(x["index_hours"] for x in rows);median_upper=statistics.median(x["observed_sensitivity_hours"][1] for x in rows)
    below=sum(x["observed_sensitivity_hours"][1]<20 for x in rows)
    return {"status":"qualified","metric":"predeclared CPU-component Regtest reference index; not Mainnet hours", "factor":factor,
        "reference_startup_median_seconds":sn,"reference_postRPC_median_seconds":pn,"cases":rows,"median_index_hours":median_index,
        "median_upper_index_hours":median_upper,"individual_upper_below20":below,"worst_upper_index_hours":max(x["observed_sensitivity_hours"][1] for x in rows),
        "under20_index_gate":median_upper<20 and below>=3,"requires_separate_correctness_unit_and_raw_feature_acceptance":True,
        "mainnet_duration_forecast":None,"uncertainty_label":"Observed calibration/counter/reference sensitivity; not statistical confidence interval"}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--reference',type=Path,required=True);p.add_argument('--target',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    try:result=compute(json.loads(a.reference.read_text()),json.loads(a.target.read_text()))
    except (ValueError,KeyError,TypeError) as e:result={"status":"inconclusive","reason":str(e),"under20_index_gate":False,"mainnet_duration_forecast":None}
    a.output.write_text(json.dumps(result,indent=2)+'\n');print(json.dumps({k:result.get(k) for k in ('status','median_index_hours','median_upper_index_hours','individual_upper_below20','under20_index_gate','reason')},separators=(',',':')))
    return 0 if result['status']=='qualified' else 2
if __name__=='__main__':raise SystemExit(main())
