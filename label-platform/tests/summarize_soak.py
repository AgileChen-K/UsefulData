"""Generate Markdown from a completed browser_soak.py or soak_v11.py log."""
import argparse
import ast
import math
from pathlib import Path
import re


def percentiles(values):
    ordered = sorted(values)
    return [len(values), *[ordered[math.ceil(q*len(values))-1] for q in (.5,.95,.99,.999,1)],
            sum(t>250 for t in values),sum(t>500 for t in values)]


def table(title,rows):
    print(f"\n### {title}（毫秒）\n")
    print("| 分组 | 次数 | P50 | P95 | P99 | P99.9 | 最大 | 超过 250 | 超过 500 |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for label,values in rows:
        print("| "+label+" | "+" | ".join(str(x) for x in values)+" |")


def summarize(log, p99_limit=None, window_limit=None, browser_limit=None):
    lines = log.read_text().splitlines()
    if "verified" not in lines or any("failure" in line.lower() for line in lines):
        raise ValueError("测试未完成或发生错误")
    windows,paths,frames = [],[],{}
    total = checks = None
    rss, stages, gaps, stalls = [], [], [], []
    for line in lines:
        if line.startswith("seed "):
            _,n,_,users,_,seconds = line.split()
        if line.startswith("browser checks "):
            checks = int(line.split()[-1])
        if line.startswith("stage "):
            _,users_in_stage,times = line.split(" ",2)
            stages.append((users_in_stage+" 用户",ast.literal_eval(times)))
        if line.startswith("Firefox ms "):
            data = ast.literal_eval(line.removeprefix("Firefox ms "))
            if data.get("paging")!="ok":
                raise ValueError("浏览器分页检查缺失")
            if "maxFrameGap" in data:
                gaps.append(data["maxFrameGap"])
                stalls.append(data["frameGapsOver100"])
            for key,values in data.items():
                if isinstance(values,list):
                    frames.setdefault(key,[]).extend(values)
        if line.startswith("window "):
            rss.append(float(line.split("rss MiB ")[1].split()[0]))
            windows.append((line.split()[1]+" 秒",ast.literal_eval(line[line.index("["):line.index("]")+1])))
        match = re.match(r"^(\S+) (\[[0-9., ]+\])",line)
        if match and match[1]=="all":
            total = ast.literal_eval(match[2])
        elif match:
            paths.append(("`"+match[1]+"`",ast.literal_eval(match[2])))
    if not total or total[0]!=sum(values[0] for _,values in paths):
        raise ValueError("接口统计不完整")
    if not windows or int(windows[-1][0].split()[0]) < int(seconds)-1:
        raise ValueError("缺少完整的采样窗口")
    if frames or checks is not None or browser_limit is not None:
        if not checks or set(frames) != {"samples","cleanData","operations","overview"} or any(
                len(values) != 12 * checks for values in frames.values()):
            raise ValueError("浏览器采样未完成")
    if stages and (len(stages)!=2 or sum(row[0] for _,row in stages)!=total[0]):
        raise ValueError("阶梯统计不完整")
    if gaps and len(gaps)!=checks:
        raise ValueError("帧间隔采样不完整")
    print(f"## {users} 个并发客户端，{seconds} 秒，{int(n):,} 条初始样本")
    print(f"\nHTTP 错误及断言失败为 0。采样窗口内 Web 测试进程最高 RSS 为 {max(rss)} MiB。")
    if stages:
        table("并发阶段",stages)
    table("接口", [("全部",total),*paths])
    table("每个采样窗口，按结束时间排列", windows)
    if frames:
        timings = [v for page in frames.values() for v in page]
        table("Firefox 切页",[("全部",percentiles(timings)),
                              *((k,percentiles(v)) for k,v in frames.items())])
        if gaps:
            print(f"\n在 {len(gaps)} 轮切页中，最长帧间隔 {max(gaps)} 毫秒，共 {sum(stalls)} 次帧间隔超过 100 毫秒。")
        if browser_limit is not None and percentiles(timings)[3] > browser_limit:
            raise SystemExit("Firefox 切页 P99 超过指定上限")
    if window_limit is not None and any(row[3] > window_limit for _,row in windows):
        raise SystemExit("至少一个采样窗口的 P99 超过指定上限")
    if p99_limit is not None and total[3] > p99_limit:
        raise SystemExit("整体 P99 超过指定上限")


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log",type=Path)
    parser.add_argument("--p99-limit-ms",type=float)
    parser.add_argument("--window-p99-limit-ms",type=float)
    parser.add_argument("--browser-p99-limit-ms",type=float)
    args = parser.parse_args()
    summarize(args.log,args.p99_limit_ms,args.window_p99_limit_ms,args.browser_p99_limit_ms)
