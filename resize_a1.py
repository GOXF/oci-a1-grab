#!/usr/bin/env python3
# A1 原地升配重试：运行中改规格（不关机、不删机），参考社区常见做法：
#  4/24 与 3/18 轮流（当前 >=3 核后只试 4/24），间隔自适应：
#  45 秒档（实际 45–60 秒随机，同 oci-arm-sniper），连续 20 次没 429 就缩 5s，最低 45s；每 30 轮兜底查一次实例状态，减少总请求量；SDK 不重试（每次尝试只发 1 个请求）；
#  遇 429：近期该间隔限流 >=10% 才加 15s（偶发不加），多等一倍；按各间隔的“每小时有效次数”统计挑最划算的间隔。LimitExceeded/鉴权/参数错误立即停；到 4/24 自动停。
import oci, json, time, random, datetime, sys, os, traceback
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import notify
except Exception:
    notify = None

D = os.path.dirname(os.path.abspath(__file__))
LOG = D + '/resize.log'
ST = D + '/resize_state.json'
IID = os.environ.get('A1_INSTANCE_ID') or json.load(open(D + '/params.json'))['instance_id']
GOAL = (4, 24)
STEP = (3, 18)
BASE, JIT, GAP, MAXB = 300, 60, 125, 1800
G0, GMIN, GMAX, STEP_DN, STEP_UP, OKN = 45, 45, 300, 5, 15, 20
QN = 30  # 每 30 轮（约半小时）兜底查一次实例状态；受理、409、异常时立即查

def bj():
    return (datetime.datetime.utcnow() + datetime.timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')

def log(s):
    line = f'{bj()} 北京 {s}'
    print(line, flush=True)
    with open(LOG, 'a') as f: f.write(line + '\n')

def push(s):
    log('推送: ' + s)
    if notify:
        try: notify.push(s, 'a1grab')
        except Exception as e: log(f'推送失败 {e}')

def zh(msg):
    m = (msg or "").lower()
    if "受理" in m: return msg
    if "capacity" in m: return "没容量（东京机房暂无空余 ARM 宿主机）"
    if "429" in m or "toomany" in m: return "请求太频繁，被限流（429）"
    if "limitexceeded" in m: return "超出限额（配额或服务上限）"
    if "notauthorized" in m or " 401 " in m or " 403 " in m: return "没有权限或鉴权失败"
    if "internalerror" in m: return "甲骨文内部错误"
    return msg


def card(icon, title, rows, note=None):
    # 和抢机脚本同款卡片排版
    t = (datetime.datetime.utcnow() + datetime.timedelta(hours=8)).strftime('%m-%d %H:%M')
    lines = [f'### {icon} {title}', '']
    lines += [f'- **{k}**：{v}' for k, v in rows]
    if note: lines += ['', f'> {note}']
    lines += ['', '---', f'🕒 北京 {t} · tokyo-a1 · 东京 AD-1']
    push('\n'.join(lines))


def eff(g, n, r429):
    """按这个间隔跑一小时，大约能有效提交多少次（扣掉被限流的，以及限流后多等的时间）"""
    r = r429 / n if n else 0
    per = g * (1 - r) + (g + STEP_UP) * 2 * r + 3  # 3s 左右调用耗时
    return 3600 * (1 - r) / per

def worst(ad):
    """限流最多的间隔：按限流比例、再按限流次数排；没有限流过返回 None"""
    c = [(v[1] / v[0], v[1], int(k)) for k, v in ad['stats'].items() if v[1] > 0]
    return max(c) if c else None

def floor_gap(ad):
    """最低间隔：45 秒和「限流最多的间隔 +5 秒」取大"""
    w = worst(ad)
    return max(GMIN, w[2] + STEP_DN) if w else GMIN

def best_gap(ad, need=20):
    c = [(eff(int(k), v[0], v[1]), int(k)) for k, v in ad['stats'].items() if v[0] >= need and int(k) >= floor_gap(ad)]
    return max(c) if c else None

def load():
    try: return json.load(open(ST))
    except Exception: return {'tries': 0, 'state': 'running'}

def save(st): json.dump(st, open(ST, 'w'), ensure_ascii=False)

# ---- 市场情报行：读 market.py 的累计计数做差 ----
def _mkt():
    try: return json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "market_state.json"))).get("cnt", {})
    except Exception: return {}
_mprev = _mkt()
def mline():
    global _mprev
    c = _mkt(); d = {k: c.get(k, 0) - _mprev.get(k, 0) for k in ("scan", "tokyo", "other")}; _mprev = c
    return "论坛新帖 %d · 东京抢到 %d · 其他地区 %d" % (d["scan"], d["tokyo"], d["other"])

# ---- 每小时汇总卡----
H = {'n': 0, 'cap': 0, 'rate': 0, 'nofx': 0, 'qerr': 0, 'notrun': 0, 'last': ''}
NEXT_HOUR = [0]
SPEC = ['?']
def hkey():
    return (datetime.datetime.utcnow() + datetime.timedelta(hours=8)).strftime('%Y-%m-%d %H')
def hourly(force=False):
    k = hkey()
    if not NEXT_HOUR[0]: NEXT_HOUR[0] = k; return
    if k == NEXT_HOUR[0] and not force: return
    st2 = load()
    rows = [('时段', f'{NEXT_HOUR[0][-2:]}:00–{k[-2:]}:00 北京'),
            ('当前规格', SPEC[0]), ('目标', '4 核 24GB'),
            ('本小时提交', f'{H["n"]} 次（累计 {st2.get("tries",0)} 次）')]
    res = []
    if H['cap']: res.append(f'没容量 {H["cap"]}')
    if H['rate']: res.append(f'限流 429 {H["rate"]}')
    if H['nofx']: res.append(f'受理没生效 {H["nofx"]}')
    if H['qerr']: res.append(f'查询失败 {H["qerr"]}')
    if H['notrun']: res.append(f'不在运行 {H["notrun"]}')
    if res: rows.append(('结果', ' · '.join(res)))
    rows.append(('本小时限流', f'{H["rate"]} 次（{(H["rate"]*100//H["n"]) if H["n"] else 0}%）'))
    if H['last']: rows.append(('最近一次', H['last'][:120]))
    ad = st2.get('ad', {})
    if ad:
        bad = ad.get('bad')
        rows.append(('自适应间隔', f'当前 {ad.get("gap")} 秒' + (f' · {bad} 秒会被限流' if bad else ' · 还没碰到限流')))
        ss = sorted(ad.get('stats', {}).items(), key=lambda x: int(x[0]))
        if ss:
            rows.append(('各间隔统计', '；'.join(f'{k}秒 {v[0]}次 限流{(v[1]*100//v[0]) if v[0] else 0}% ≈每小时{eff(int(k), v[0], v[1]):.0f}次' for k, v in ss)))
        b = best_gap(ad)
        if b: rows.append(('目前最划算', f'{b[1]} 秒（每小时有效约 {b[0]:.0f} 次）'))
        w = worst(ad)
        rows.append(('限流最多', f'{w[2]} 秒（{w[1]} 次，{w[0]:.0%}）' if w else '还没有'))
        rows.append(('最低间隔', f'{floor_gap(ad)} 秒'))
    rows.append(('市场情报', mline()))
    card('⏳', 'A1 升配 每小时进度', rows, '机器一直开着，不关机。')
    for x in H: H[x] = 0 if x != 'last' else ''
    NEXT_HOUR[0] = k
def zz(sec):
    end = time.time() + sec
    while time.time() < end:
        time.sleep(min(60, max(1, end - time.time()))); hourly()

cfg = oci.config.from_file()
cc = oci.core.ComputeClient(cfg, timeout=(20, 60))

def cur():
    i = cc.get_instance(IID).data
    return i.lifecycle_state, float(i.shape_config.ocpus), float(i.shape_config.memory_in_gbs)

def attempt(o, m):
    """返回 'ok' / 'cap' / 'rate' / 'fatal:<msg>'"""
    try:
        cc.update_instance(IID, oci.core.models.UpdateInstanceDetails(
            shape_config=oci.core.models.UpdateInstanceShapeConfigDetails(ocpus=o, memory_in_gbs=m)))
    except oci.exceptions.ServiceError as e:
        msg = f'{e.status} {e.code} {e.message}'
        if e.status == 429: return 'rate', msg
        if e.status == 409: return 'state', msg  # 实例状态不对（如没在运行），回头查状态
        if 'capacity' in (e.message or '').lower() or e.status >= 500: return 'cap', msg
        return 'fatal', msg
    except Exception as e:
        return 'cap', f'网络/其他 {e}'
    # 接受后等实例回到 RUNNING 并确认规格
    t0 = time.time()
    while time.time() - t0 < 1200:
        time.sleep(20)
        try:
            ls, co, cm = cur()
        except Exception:
            continue
        if ls == 'RUNNING' and co >= o and cm >= m: return 'ok', f'{co:g}核/{cm:g}G RUNNING'
        if ls == 'RUNNING' and time.time() - t0 > 120 and co < o: return 'cap', f'已受理但未生效，仍 {co:g}核/{cm:g}G'
    return 'cap', '受理后 20 分钟未确认'

st = load()
if st.get('state') == 'done':
    log('已完成，退出'); sys.exit(0)
ad = st.setdefault('ad', {'gap': G0, 'bad': None, 'ok': 0, 'stats': {}})
log(f'启动：A1 原地升配重试（自适应间隔，当前 {ad["gap"]}s），目标 4核/24G')
card('🔧', 'A1 升配方式已更新', [('方式', '4+24 和 3+18 轮流试（到 3 核后只试 4+24）'),
     ('间隔', f'当前 {ad["gap"]}–{ad["gap"] + 15} 秒随机；最低 {floor_gap(ad)} 秒，永不低于 {GMIN} 秒'),
     ('规则', f'被限流就加 {STEP_UP} 秒并退避 2→30 分钟；连续 {OKN} 次没限流才缩 {STEP_DN} 秒，最多缩回最低间隔'),
     ('最低线', f'{GMIN} 秒与「限流最多的间隔 +{STEP_DN} 秒」取大'), ('请求量', f'每 {QN} 轮才查一次实例状态')], '机器一直开着，不关机。')
flip = 0; qn = 0; need_q = True
while True:
    if need_q or qn % QN == 0:
        try:
            ls, co, cm = cur(); need_q = False
        except Exception as e:
            log(f'查询实例失败 {e}'); H['qerr'] += 1; H['last'] = f'查询实例失败 {e}'; zz(ad['gap']); continue
    qn += 1
    SPEC[0] = f'{co:g}核/{cm:g}G {ls}'
    hourly()
    if co >= GOAL[0] and cm >= GOAL[1]:
        st['state'] = 'done'; save(st)
        card('🎉', 'A1 升配成功！', [('规格', f'{co:g} 核 {cm:g}GB'), ('状态', ls), ('IP', '不变')], '升配脚本已自动停止。')
        break
    if ls != 'RUNNING':
        log(f'实例状态 {ls}，不动，等下一轮'); H['notrun'] += 1; H['last'] = f'实例状态 {ls}'
        if H['notrun'] == 1: card('⚠️', 'A1 不在运行', [('状态', ls)], '脚本不动它，只等它恢复。')
        need_q = True; zz(BASE); continue
    if co < STEP[0] and flip % 2 == 1: o, m = STEP
    else: o, m = GOAL
    flip += 1
    st['tries'] = st.get('tries', 0) + 1; st['last'] = bj()
    r, msg = attempt(o, m)
    if r == 'state':
        log(f'实例状态不对，先查状态：{msg}'); need_q = True; zz(ad['gap']); continue
    if r == 'ok' or '受理' in msg: need_q = True
    g = ad['gap']; sk = str(g)
    stt = ad['stats'].setdefault(sk, [0, 0]); stt[0] += 1
    log(f'第{st["tries"]}次 试 {o}核/{m}G（当前 {co:g}/{cm:g}，间隔 {g}s）→ {r} {msg}')
    H['n'] += 1; H['last'] = f'试 {o}核/{m}G → {zh(msg)}'
    if r == 'cap': H['nofx' if '受理' in msg else 'cap'] += 1
    if r == 'cap' and '受理' in msg: card('⚠️', 'A1 升配受理但没生效', [('尝试', f'{o} 核 {m}GB'), ('结果', zh(msg))], '机器照常运行。')
    if r == 'ok':
        save(st)
        if (o, m) != GOAL:
            card('📈', 'A1 升配进展', [('已升到', f'{o} 核 {m}GB'), ('下一步', '继续抢 4 核 24GB')])
        continue
    if r == 'fatal':
        st['state'] = 'stopped'; st['err'] = msg; save(st)
        card('⛔', 'A1 升配已停止', [('原因', '非容量错误'), ('错误', zh(msg)[:150])], '机器未改动，等你处理。')
        break
    rec = ad.setdefault('recent', []); rec.append([g, 1 if r == 'rate' else 0]); del rec[:-20]
    if r == 'rate':
        H['rate'] += 1; stt[1] += 1; ad['ok'] = 0
        same = [x for x in rec if x[0] == g]
        rr = sum(x[1] for x in same) / len(same)
        if len(same) < 5 or rr >= 0.10:
            # 近期在这个间隔被限流比例 >=10%（或样本太少）→ 判定太快，加间隔
            ad['bad'] = g; ad['gap'] = min(g + STEP_UP, GMAX)
            log(f'被限流：{g}s 近期限流 {rr:.0%}，间隔改为 {ad["gap"]}s')
        else:
            log(f'被限流：{g}s 近期限流仅 {rr:.0%}，偶发，间隔不变')
        ad['r429'] = ad.get('r429', 0) + 1
        wait = min(120 * 2 ** (ad['r429'] - 1), 1800)  # 连续限流：2→4→8→16→30 分钟
        log(f'连续限流 {ad["r429"]} 次，先停 {wait // 60} 分钟')
        save(st); zz(wait); continue
    ad['r429'] = 0
    ad['ok'] += 1
    if ad['ok'] >= OKN:
        floor = floor_gap(ad)
        b = best_gap(ad)
        if g - STEP_DN >= floor:
            ad['gap'] = g - STEP_DN; log(f'连续 {OKN} 次没被限流，间隔缩到 {ad["gap"]}s')
        elif b and b[1] != g and b[0] > eff(g, *ad['stats'][sk]) * 1.05:
            ad['gap'] = b[1]; log(f'按统计改用最划算的 {b[1]}s（每小时有效约 {b[0]:.0f} 次）')
        ad['ok'] = 0
    save(st)
    ad['gap'] = max(ad['gap'], floor_gap(ad))  # 硬底线：不低于 45 秒，也不低于限流最多的间隔+5 秒
    zz(ad['gap'] + random.randint(0, 15))  # 随机抖动：45 秒档即 45–60 秒


