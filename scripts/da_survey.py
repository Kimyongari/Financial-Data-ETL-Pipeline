"""공시 원문 3,000건 구조 분석 — 감가상각 표의 위치와 문서 골격 타입."""
import bisect
import collections
import csv
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from db.connection import query
from derived import repo

OUT = pathlib.Path(__file__).resolve().parent.parent / "tests"
TABLE_RE = re.compile(r"<TABLE[^>]*>.*?</TABLE>", re.I | re.S)
TITLE_RE = re.compile(r"<TITLE[^>]*>(.*?)</TITLE>", re.I | re.S)
TAG_RE = re.compile(r"<[^>]+>")
DA_KW = ("감가상각", "상각비", "상각액")

rows = query(sql = """
SELECT r.rcept_no, r.corp_code, c.corp_name, r.corp_cls, r.reprt_code,
       extract(year from r.rcept_dt)::int AS y,
       EXISTS (SELECT 1 FROM derived.calc_metrics m
                WHERE m.corp_code = r.corp_code AND m.da_source = 'fca') AS has_fca
  FROM dart.report_meta r JOIN dart.corp_list c USING (corp_code)
 WHERE r.doc_status = 'done'
 ORDER BY md5(r.rcept_no) LIMIT 3000""")
print(f"표본 {len(rows)}건", flush = True)

def skeleton(titles):
    if not titles:
        return "TITLE없음"
    first5 = " | ".join(t for _, t in titles[:6])
    if "독립된 감사인" in first5 or "감사보고서" in first5:
        return "감사보고서 첨부형"
    if "회사의 개요" in first5 or first5.startswith("목 차 | 【"):
        return "정기보고서 표준형"
    return "기타형"

def table_type(block):
    if "판매비와관리비" in block or "판매비와 관리비" in block:
        return "판관비명세"
    if "영업활동" in block:
        return "현금흐름표"
    if "기초" in block and "기말" in block:
        return "변동표"
    return "기타표"

def bucket(title_text):
    t = title_text or ""
    if not t:
        return "무제목구간"
    if "주석" in t and "연결" in t:
        return "연결주석"
    if "주석" in t:
        return "주석(별도/불명)"
    if "연결재무제표" in t:
        return "연결재무제표 본문"
    if "재무제표" in t:
        return "재무제표 본문"
    if "사업" in t or "원재료" in t or "설비" in t:
        return "사업의내용 등"
    return "기타섹션"

recs = []
for i, (rcept_no, _corp, name, cls, reprt, y, has_fca) in enumerate(rows, 1):
    doc = repo.origin_text(rcept_no = rcept_no)
    if not doc:
        continue
    titles = [(m.start(), re.sub(r"\s+", " ", TAG_RE.sub("", m.group(1))).strip())
              for m in TITLE_RE.finditer(doc)]
    tpos = [p for p, _ in titles]
    da_buckets = collections.Counter()
    da_types = collections.Counter()
    has_roll = has_cf_da = False
    for m in TABLE_RE.finditer(doc):
        b = m.group(0)
        if not any(k in b for k in DA_KW):
            continue
        # 이 표를 감싸는 구간의 제목
        j = bisect.bisect_right(tpos, m.start()) - 1
        sect = bucket(titles[j][1] if j >= 0 else "")
        tt = table_type(b)
        da_buckets[sect] += 1
        da_types[tt] += 1
        if tt == "변동표" and any(k in b for k in ("유형자산","무형자산","사용권","투자부동산")):
            has_roll = True
        if tt == "현금흐름표":
            has_cf_da = True
    recs.append({
        "rcept_no": rcept_no, "corp_name": name, "corp_cls": cls or "",
        "reprt_code": reprt or "미상", "year": y, "has_fca": has_fca,
        "skeleton": skeleton(titles), "n_titles": len(titles),
        "da_tables": sum(da_buckets.values()),
        "cf_da": has_cf_da, "rollforward": has_roll,
        "top_bucket": (da_buckets.most_common(1)[0][0] if da_buckets else "없음"),
        "buckets": dict(da_buckets), "types": dict(da_types),
    })
    if i % 300 == 0:
        print(f"{i}/{len(rows)}", flush = True)

with (OUT / "da_location_survey.csv").open("w", newline = "") as f:
    w = csv.writer(f)
    w.writerow(["rcept_no","corp_name","corp_cls","reprt_code","year","has_fca",
                "skeleton","n_titles","da_tables","cf_da","rollforward","top_bucket"])
    for r in recs:
        w.writerow([r[k] for k in ["rcept_no","corp_name","corp_cls","reprt_code","year",
                                    "has_fca","skeleton","n_titles","da_tables","cf_da",
                                    "rollforward","top_bucket"]])

(OUT / "da_location_survey_raw.json").write_text(json.dumps(recs, ensure_ascii = False))
print(f"완료 — {len(recs)}건 기록", flush = True)
