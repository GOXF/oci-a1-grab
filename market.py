#!/usr/bin/env python3
# A1 市场情报：每 5 分钟读 NodeSeek / V2EX 最新帖 RSS，找「别人抢到甲骨文 ARM」的帖子。
# 东京：立即推送（醒目）。其他地区：攒起来，每 6 小时最多一条低调汇总。
# 独立运行，不影响抢机/升配脚本；grab_a1.py / resize_a1.py 的每小时卡读 market_state.json 的 cnt 显示本小时增量。
import json, os, re, sys, time, html, urllib.request
import xml.etree.ElementTree as ET

BASE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(BASE, 'market_state.json')
LOG = os.path.join(BASE, 'market.log')
FEEDS = [
    ('NodeSeek', 'https://rss.nodeseek.com/'),
    ('V2EX', 'https://www.v2ex.com/index.xml'),
]
DIGEST_EVERY = 6 * 3600

ORA = re.compile(r'甲骨文|龟壳|乌龟|🐢|oracle|\boci\b', re.I)
ARM = re.compile(r'(?<![a-z])arm(?![a-z])|(?<![a-z0-9])a1(?![0-9a-z])|ampere|4c24g|2c12g|4\+24|2\+12|4h24g|2h12g', re.I)
WIN = re.compile(r'抢到|开出|开到|撬到|撬开|撬出|放水|补货|有货|开机成功|到手|上车|捡到|刷到|开了|出机|放机|成功', re.I)
NEG = re.compile(r'不出|不到|抢不|开不|没抢|没开|撬不')
TOKYO = re.compile(r'东京|東京|tokyo|ap-tokyo|日本', re.I)


def bj(ts=None):
    return time.strftime('%Y-%m-%d %H:%M', time.gmtime((ts or time.time()) + 8 * 3600)) + ' 北京'


def log(s):
    with open(LOG, 'a') as f:
        f.write('%s %s\n' % (bj(), s))


def load():
    try:
        return json.load(open(STATE))
    except Exception:
        return {'seen': [], 'pending': [], 'last_digest': time.time(), 'seeded': False}


def save(st):
    st['seen'] = st['seen'][-3000:]
    st['pending'] = st['pending'][-50:]
    tmp = STATE + '.tmp'
    json.dump(st, open(tmp, 'w'), ensure_ascii=False)
    os.replace(tmp, STATE)


def fetch(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (a1market rss reader)'})
    return urllib.request.urlopen(req, timeout=20).read()


def items(name, url):
    out = []
    root = ET.fromstring(fetch(url))
    ns = {'a': 'http://www.w3.org/2005/Atom'}
    for it in root.iter('item'):
        out.append((it.findtext('title') or '', it.findtext('link') or '', it.findtext('description') or ''))
    for it in root.findall('.//a:entry', ns):
        link = it.find('a:link', ns)
        out.append((it.findtext('a:title', '', ns), link.get('href') if link is not None else '',
                    it.findtext('a:content', '', ns) or it.findtext('a:summary', '', ns)))
    res = []
    for t, l, d in out:
        d = re.sub(r'<[^>]+>', ' ', html.unescape(d or ''))
        res.append((name, t.strip(), l.strip(), re.sub(r'\s+', ' ', d)[:400]))
    return res


def classify(title, desc):
    txt = title + ' ' + desc
    if NEG.search(title):
        return None
    if not (ORA.search(txt) or (ARM.search(title) and WIN.search(title))):
        return None
    if not WIN.search(txt):
        return None
    return 'tokyo' if TOKYO.search(txt) else 'other'


def push(text):
    sys.path.insert(0, BASE)
    import notify
    return notify.push(text, 'a1market')


def main():
    st = load()
    seen = set(st['seen'])
    new = []
    for name, url in FEEDS:
        try:
            for it in items(name, url):
                if it[2] and it[2] not in seen:
                    new.append(it)
        except Exception as e:
            log('%s 读取失败: %s' % (name, e))
    for name, title, link, desc in new:
        st['seen'].append(link); seen.add(link)
        kind = classify(title, desc)
        if not st.get('seeded'):
            continue
        c = st.setdefault('cnt', {'scan': 0, 'tokyo': 0, 'other': 0})
        c['scan'] += 1
        if not kind:
            continue
        c[kind] += 1
        log('%s %s %s %s' % (kind, name, title, link))
        if kind == 'tokyo':
            ch = push('🔥【市场情报】东京有人发帖：可能抢到/放机\n%s（%s）\n%s\n%s\n（仅标题关键词判断，点开核实）' % (title, name, link, bj()))
            log('tokyo push -> %s' % ch)
        else:
            st['pending'].append('%s｜%s %s' % (name, title, link))
    if not st.get('seeded'):
        st['seeded'] = True
        log('首次运行：已记下现有 %d 帖，不推送' % len(seen))
    if st['pending'] and time.time() - st.get('last_digest', 0) >= DIGEST_EVERY:
        body = '\n'.join('· ' + p for p in st['pending'][-15:])
        ch = push('市场动态（其他地区，仅参考）\n%s\n%s' % (body, bj()))
        log('digest %d 条 -> %s' % (len(st['pending']), ch))
        st['pending'] = []
        st['last_digest'] = time.time()
    save(st)


if __name__ == '__main__':
    main()


