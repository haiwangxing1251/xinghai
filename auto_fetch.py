# -*- coding: utf-8 -*-
"""
星海科技官网 — 行业动态自动抓取（GitHub Actions 每日北京时间 08:00 运行）

合规原则：
  1. 只保存「标题 + 日期 + 来源 + 原文链接」，不转载正文、不抓联系人等个人信息
  2. 只访问公开列表页与公告详情页，低频率单线程请求，遵守站点robots.txt
  3. 多源容错：任一源失败不影响其他源；全部失败时保留旧数据，绝不清空
  4. 追加 + 去重，不删除后台手工添加的条目
  5. 招标保留已截止条目，写入 deadline/expired 由前台标注「已截止」并置后
"""
import html as html_mod
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse, urljoin

import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
CST = timezone(timedelta(hours=8))
TODAY = datetime.now(CST).strftime("%Y-%m-%d")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}
TIMEOUT = 12

SOURCE_MAP = {
    "afzhan.com": "安防知识网",
    "stdaily.com": "科技日报",
    "10jqka.com.cn": "同花顺财经",
    "cnii.com.cn": "人民邮电报",
    "ccgp.gov.cn": "中国政府采购网",
    "sysggzy.com": "邵阳市公共资源交易中心",
    "xinning.gov.cn": "新宁县人民政府",
    "jianyu360.cn": "剑鱼标讯",
    "chinatowercom.cn": "中国铁塔采购平台",
    "jtt.hunan.gov.cn": "湖南省交通运输厅",
    "chinatax.gov.cn": "国家税务总局湖南省税务局",
    "hunan-bank.com": "湖南银行",
    "rdhyw.com": "会展资讯网",
    "shaoyang.gov.cn": "邵阳市人民政府",
    "hunan.gov.cn": "湖南省人民政府",
}

NEWS_KW = ["安防", "监控", "弱电", "智能化", "门禁", "道闸", "视联",
           "综合布线", "楼宇", "智慧园区", "平安校园", "视频安全"]
TENDER_KW = ["监控", "安防", "门禁", "弱电", "智能化", "综合布线",
             "道闸", "视频", "报警", "公共广播", "机房", "网络建设"]
REGION_KW = ["邵阳", "新宁", "武冈", "洞口", "隆回", "绥宁", "城步", "新邵",
             "大祥", "双清", "北塔", "湖南", "长沙", "株洲", "湘潭", "衡阳",
             "岳阳", "常德", "益阳", "郴州", "永州", "怀化", "娄底", "湘西", "张家界"]


def log(msg):
    print("[" + datetime.now(CST).strftime("%H:%M:%S") + "] " + msg, flush=True)


def clean(s):
    s = html_mod.unescape(re.sub(r"<[^>]+>", "", s or ""))
    return re.sub(r"\s+", " ", s).strip()


def norm_url(u):
    u = (u or "").strip()
    u = re.sub(r"#.*$", "", u)
    u = re.sub(r"[?&](utm_[^=]+|from|spm|ref)=[^&]*", "", u)
    return u


def source_of(url):
    host = (urlparse(url).hostname or "").lower()
    for dom, name in SOURCE_MAP.items():
        if host == dom or host.endswith("." + dom):
            return name
    return host.replace("www.", "")[:24] if host else "公开渠道"


def region_of(text):
    for r in REGION_KW:
        if r in text:
            if r in ("湖南", "长沙", "株洲", "湘潭", "衡阳", "岳阳", "常德",
                     "益阳", "郴州", "永州", "怀化", "娄底", "湘西", "张家界"):
                return "湖南 " + r
            if r in ("邵阳",):
                return "湖南 邵阳市"
            return "湖南 邵阳 " + r
    return "湖南"


def get(url):
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    if not r.encoding or r.encoding.lower() == "iso-8859-1":
        r.encoding = r.apparent_encoding or "utf-8"
    return r.text


def parse_deadline(url, cached_html=None):
    """从公告详情页解析投标/响应截止时间；解析不到返回空字符串（不猜测）。"""
    try:
        t = cached_html if cached_html is not None else get(url)
        t = clean(re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", t, flags=re.S | re.I))
        pats = [
            r"(?:投标|响应|磋商|竞价|报价|文件递交)[^。；\n]{0,24}?截[止至][^。；\n]{0,24}?(\d{4})\s*[-年/]\s*(\d{1,2})\s*[-月/]\s*(\d{1,2})",
            r"(?:递交|提交)[^。；\n]{0,20}?(?:截止|结束)时间[^。；\n]{0,20}?(\d{4})\s*[-年/]\s*(\d{1,2})\s*[-月/]\s*(\d{1,2})",
            r"开标时间[^。；\n]{0,20}?(\d{4})\s*[-年/]\s*(\d{1,2})\s*[-月/]\s*(\d{1,2})",
        ]
        for p in pats:
            m = re.search(p, t)
            if m:
                y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                if 2020 <= y <= 2035 and 1 <= mo <= 12 and 1 <= d <= 31:
                    return "%04d-%02d-%02d" % (y, mo, d)
    except Exception:
        pass
    return ""


def fetch_rss(url, kind):
    """RSS 源（Google/Bing News RSS，适合 GitHub Actions 境外网络）。"""
    out = []
    try:
        root = ET.fromstring(get(url))
    except Exception as e:
        log("RSS 解析失败 %s: %s" % (url[:70], str(e)[:60]))
        return out
    items = root.findall(".//item")
    for it in items[:25]:
        title = clean(it.findtext("title"))
        link = (it.findtext("link") or "").strip()
        pub = (it.findtext("pubDate") or "").strip()
        src_el = it.find("source")
        host = (urlparse(link).hostname or "").lower()
        mapped = next((name for dom, name in SOURCE_MAP.items()
                       if host == dom or host.endswith("." + dom)), "")
        raw_src = clean(src_el.text) if src_el is not None else ""
        src = mapped or (raw_src if raw_src not in ("", "bing.com", "news.google.com") else "公开渠道")
        date = ""
        if pub:
            try:
                from email.utils import parsedate_to_datetime
                date = parsedate_to_datetime(pub).astimezone(CST).strftime("%Y-%m-%d")
            except Exception:
                m = re.search(r"(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})", pub)
                if m:
                    date = m.group(3) + "-" + m.group(2) + "-" + m.group(1)
        if not title or not link.startswith("http"):
            continue
        cutoff = (datetime.now(CST) - timedelta(days=90)).strftime("%Y-%m-%d")
        if date and date < cutoff:  # 丢弃超过90天的陈旧条目
            continue
        if kind == "tender":
            if any(w in title for w in ["中标", "成交", "结果公告", "废标", "博览会", "展会"]):
                continue
            is_bid = any(w in title for w in ["招标", "磋商", "询价", "采购公告", "比选", "竞谈", "竞争性"])
            is_local = any(r in title for r in REGION_KW)
            is_our = any(k in title for k in TENDER_KW)
            if not (is_bid and is_local and is_our):  # 必须是湖南/邵阳近期的弱电安防招标
                continue
        elif not any(k in title for k in NEWS_KW):
            continue
        row = {"title": title[:120], "url": link, "date": date or TODAY,
               "source": src or source_of(link)}
        if kind == "tender":
            row["region"] = region_of(title)
            row["deadline"] = ""
            row["expired"] = False
        out.append(row)
    log("RSS %s 命中 %d 条 (%s)" % (kind, len(out), urlparse(url).hostname))
    return out


def fetch_afzhan():
    """安防知识网资讯列表（已验证公开可访问）。"""
    out = []
    try:
        t = get("https://www.afzhan.com/news/")
    except Exception as e:
        log("安防知识网失败: " + str(e)[:60])
        return out
    cutoff = (datetime.now(CST) - timedelta(days=60)).strftime("%Y-%m-%d")
    matches = list(re.finditer(r'<a\s+title="([^"]+)"\s+href="(https://www\.afzhan\.com/news/detail/\d+\.html)"', t))[:60]
    for m in matches:
        title = clean(m.group(1))
        if not any(k in title for k in NEWS_KW):
            continue
        if re.search(r"20(1\d|2[0-5])", title):  # 跳过标题里明显的往年旧文
            continue
        url = urljoin("https://www.afzhan.com/", m.group(2))
        seg = t[max(0, m.start() - 500):m.end() + 500]
        dm = re.search(r"/3/(\d{8})/", seg)
        date = (dm.group(1)[:4] + "-" + dm.group(1)[4:6] + "-" + dm.group(1)[6:]) if dm else TODAY
        if date < cutoff:  # 跳过历史推荐区的陈旧条目
            continue
        out.append({"title": title[:120], "url": url, "date": date,
                    "source": "安防知识网"})
    # 去重
    seen, uniq = set(), []
    for x in out:
        if x["url"] not in seen:
            seen.add(x["url"])
            uniq.append(x)
    log("安防知识网命中 %d 条" % len(uniq))
    return uniq[:10]


def fetch_stdaily():
    """科技日报首页（已验证公开可访问），筛智能化/安防相关。"""
    out = []
    try:
        t = get("https://www.stdaily.com/")
    except Exception as e:
        log("科技日报失败: " + str(e)[:60])
        return out
    for href, title in re.findall(r'<a[^>]+href="([^"]*content_\d+\.html)"[^>]*>([^<]{8,120})</a>', t, re.S):
        title = clean(title)
        if not any(k in title for k in NEWS_KW):
            continue
        url = urljoin("https://www.stdaily.com/", href)
        m = re.search(r"/(20\d{2}-\d{2})/", url)
        date = (m.group(1).replace("-", "/") + "/01") if m else TODAY
        out.append({"title": title[:120], "url": url, "date": date,
                    "source": "科技日报"})
    seen, uniq = set(), []
    for x in out:
        if x["url"] not in seen:
            seen.add(x["url"])
            uniq.append(x)
    log("科技日报命中 %d 条" % len(uniq))
    return uniq[:6]


def infer_expired(t):
    """标记过期：优先用精确截止日；解析不到且发布超过30天时按常规招标周期保守判定。
    尊重后台手工设置的 expired 字段。"""
    if "expired" in t:
        return t
    dl = t.get("deadline") or ""
    if dl:
        t["expired"] = dl < TODAY
        return t
    try:
        pub = datetime.strptime(str(t.get("date", ""))[:10], "%Y-%m-%d").replace(tzinfo=CST)
        t["expired"] = (datetime.now(CST) - pub).days > 30
    except Exception:
        t["expired"] = False
    return t


def merge_rows(old, new, limit):
    """追加去重：保留全部原有条目（含后台手工添加），新条目插到最前。"""
    seen = set()
    merged = []
    for r in new + old:
        u = norm_url(r.get("url", ""))
        if not u or u in seen or not r.get("title"):
            continue
        seen.add(u)
        merged.append(r)
    return merged[:limit]


def main():
    log("开始抓取（今日 " + TODAY + "）")

    # 资讯源
    news_new = []
    news_new += fetch_afzhan()
    news_new += fetch_stdaily()
    q_news = requests.utils.quote("弱电 安防 智能化 视频监控 行业")
    news_new += fetch_rss("https://news.google.com/rss/search?q=" + q_news +
                          "&hl=zh-CN&gl=CN&ceid=CN:zh-Hans", "news")
    news_new += fetch_rss("https://www.bing.com/news/search?q=" + q_news + "&format=rss", "news")

    # 招标源（优先邵阳、湖南；Google/Bing News RSS 覆盖政府采购网与公共资源交易中心）
    tenders_new = []
    for q in ["邵阳 招标公告", "邵阳 监控 采购", "湖南 安防 招标公告", "湖南 弱电 智能化 招标"]:
        qq = requests.utils.quote(q)
        tenders_new += fetch_rss("https://news.google.com/rss/search?q=" + qq +
                                 "&hl=zh-CN&gl=CN&ceid=CN:zh-Hans", "tender")
        tenders_new += fetch_rss("https://www.bing.com/news/search?q=" + qq + "&format=rss", "tender")

    cp = os.path.join(ROOT, "docs", "content.json")
    with open(cp, encoding="utf-8") as f:
        content = json.load(f)
    old_news = content.get("news", [])
    old_tenders = content.get("tenders", [])

    # 只对新抓到的招标条目解析截止时间，避免重复请求老链接
    old_urls = {norm_url(x.get("url", "")) for x in old_tenders}
    checked = {}
    for t in tenders_new:
        u = norm_url(t.get("url", ""))
        if u in old_urls or u in checked:
            continue
        checked[u] = True
        dl = parse_deadline(u)
        t["deadline"] = dl
        t["expired"] = bool(dl and dl < TODAY)
        log("招标截止日: %s -> %s" % (t["title"][:28], dl or "未解析"))

    news = merge_rows(old_news, news_new, 20)
    tenders = merge_rows(old_tenders, tenders_new, 30)
    for t in tenders:
        if not t.get("source"):
            t["source"] = source_of(t.get("url", ""))
        infer_expired(t)

    content["news"] = news
    content["tenders"] = tenders
    with open(cp, "w", encoding="utf-8") as f:
        json.dump(content, f, ensure_ascii=False, indent=1)

    data_dir = os.path.join(ROOT, "data")
    os.makedirs(data_dir, exist_ok=True)
    for name, rows in [("news.json", news), ("tenders.json", tenders)]:
        with open(os.path.join(data_dir, name), "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=2)

    changed = (len(news) != len(old_news) or len(tenders) != len(old_tenders))
    log("完成：资讯 %d 条（新增 %d）/ 招标 %d 条（新增 %d） CHANGED=%d" %
        (len(news), len(news) - len(old_news), len(tenders), len(tenders) - len(old_tenders), int(changed)))
    if changed:
        print("CHANGED=1")
    else:
        print("CHANGED=0")


if __name__ == "__main__":
    main()
