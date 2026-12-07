#!/usr/bin/env python3
# Grab an OCI A1.Flex instance (default 2 OCPU/12GB). Runs as systemd service; stops itself on success.
import oci, time, json, os, random, datetime, subprocess
CFG=oci.config.from_file(os.path.expanduser('~/.oci/config'))
P=json.load(open(os.path.expanduser('~/a1grab/params.json')))
C=oci.core.ComputeClient(CFG)
STATE=os.path.expanduser('~/a1grab/state.json')
def log(m):
    t=datetime.datetime.utcnow()+datetime.timedelta(hours=8)
    print(t.strftime('%Y-%m-%d %H:%M:%S 北京'),m,flush=True)
ZH=[('Out of host capacity','东京暂时没有空闲的 A1 机器（没货，继续等）'),
    ('Too many requests','请求太频繁，被限流'),('TooManyRequests','请求太频繁，被限流'),
    ('LimitExceeded','超出账户配额上限'),('NotAuthorized','没有权限'),('NotAuthenticated','认证失败'),
    ('InternalError','甲骨文内部错误'),('Service Unavailable','服务暂时不可用'),('InvalidParameter','参数不对')]
def zh(msg):
    for en,c in ZH:
        if en.lower() in msg.lower(): return '%s｜%s'%(c,msg)
    return msg

SRC = 'a1grab'
def wx(text):
    import sys as _s; _s.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import notify
    try:
        ch = notify.push(text, SRC)
    except Exception as e:
        ch = 'error %r' % e
    if ch not in ('sct','none'): print('push via %s' % ch, flush=True)

def card(icon,title,rows,note=None):
    t=(datetime.datetime.utcnow()+datetime.timedelta(hours=8)).strftime('%m-%d %H:%M')
    lines=['### %s %s'%(icon,title),'']
    lines+=['- **%s**：%s'%(k,v) for k,v in rows]
    if note: lines+=['','> %s'%note]
    lines+=['','---','🕒 北京 %s · %s'%(t,P['name'])]
    wx('\n'.join(lines))
SPEC='%s 核 %sGB · %sGB 盘'%(P.get('ocpus',2),P.get('mem_gb',12),P['boot_gb'])
def save(d): json.dump(d,open(STATE,'w'),ensure_ascii=False)
def exists():
    for i in oci.pagination.list_call_get_all_results(C.list_instances,P['compartment']).data:
        if i.display_name==P['name'] and i.lifecycle_state not in ('TERMINATED','TERMINATING'): return i
det=oci.core.models.LaunchInstanceDetails(
  compartment_id=P['compartment'],availability_domain=P['ad'],display_name=P['name'],
  shape='VM.Standard.A1.Flex',shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(ocpus=P.get('ocpus',2),memory_in_gbs=P.get('mem_gb',12)),
  source_details=oci.core.models.InstanceSourceViaImageDetails(image_id=P['image'],boot_volume_size_in_gbs=P['boot_gb']),
  create_vnic_details=oci.core.models.CreateVnicDetails(subnet_id=P['subnet'],assign_public_ip=True),
  metadata={'ssh_authorized_keys':open(os.path.expanduser(P.get('ssh_pub','~/a1grab/a1.pub'))).read().strip()})
# 容量报告高频探货 + 提交按 2 分钟节奏。
# 实测：提交(launch)间隔 ~60s 时 99% 被 429，≥120s 只有 1%；容量报告与提交不共用限流，5 次/秒连查 50 次无 429。
PROBE=10        # 容量报告每 10 秒查一次
LGAP=125        # 两次提交最短间隔（秒）
BLIND=125       # 不管报告有没有货，每 125 秒都提交一次（实测比只看报告更容易抢到）
CAP=oci.core.models.CreateComputeCapacityReportDetails(compartment_id=CFG['tenancy'],availability_domain=P['ad'],
  shape_availabilities=[oci.core.models.CreateCapacityReportShapeAvailabilityDetails(instance_shape='VM.Standard.A1.Flex',
  instance_shape_config=oci.core.models.CapacityReportInstanceShapeConfig(ocpus=P.get('ocpus',2),memory_in_gbs=P.get('mem_gb',12)))])
def probe():
    a=C.create_compute_capacity_report(CAP).data.shape_availabilities[0]
    return a.availability_status, a.available_count
_st=json.load(open(STATE)) if os.path.exists(STATE) else {}
n=_st.get('tries',0); ptot=_st.get('probes',0); avtot=_st.get('avail',0)
def save(d):
    d.update(probes=ptot,avail=avtot); json.dump(d,open(STATE,'w'),ensure_ascii=False)
lgap=LGAP; last_launch=0; last_sum=time.time(); hstart=time.time(); warned=set()
errs={}; hn=0; pn=0; pav=0; perr=0; pgap=PROBE; last_av_log=0
def H(): return (datetime.datetime.utcnow()+datetime.timedelta(hours=8)).strftime('%H:%M')
_first=not os.path.exists(STATE)
card('🤖','A1 抢机已启动' if _first else 'A1 抢机已重启',[('配置',SPEC),('方式','每 10 秒查库存，有货立刻提交；没货也每 125 秒提交一次'),('累计提交','%d 次'%n)],'每小时汇报进度，抢到/异常立刻通知。')
log('mode: probe every %ds, launch gap %ds, blind launch every %ds'%(PROBE,LGAP,BLIND))
while True:
    if time.time()-last_sum>=3600:
        summ=' · '.join('%s %d 次'%(k,v) for k,v in sorted(errs.items(),key=lambda x:-x[1])) or '无'
        card('⏳','每小时进度',[('时段','%s–%s 北京'%((datetime.datetime.utcfromtimestamp(hstart)+datetime.timedelta(hours=8)).strftime('%H:%M'),H())),
             ('本小时查库存','%d 次 · 有货 %d 次 · 出错 %d 次'%(pn,pav,perr)),('本小时提交','%d 次'%hn),('提交结果',summ),
             ('累计','查库存 %d 次 · 有货 %d 次 · 提交 %d 次'%(ptot,avtot,n)),('提交间隔','%d 秒'%lgap)],'还在抢。抢到或出异常会立刻通知。')
        errs={}; hn=0; pn=0; pav=0; perr=0; last_sum=time.time(); hstart=time.time()
    st=None
    try:
        st,cnt=probe(); pn+=1; ptot+=1; pgap=PROBE
        if st=='AVAILABLE':
            pav+=1; avtot+=1
            if time.time()-last_av_log>60: log('probe: AVAILABLE count=%s'%cnt); last_av_log=time.time()
        elif st not in ('OUT_OF_HOST_CAPACITY',):
            log('probe: %s'%st)
    except oci.exceptions.ServiceError as e:
        pn+=1; ptot+=1; perr+=1; pgap=min(pgap*2,120); log('probe error %s %s; probe gap %ds'%(e.status,e.message[:80],pgap))
    except Exception as e:
        pn+=1; ptot+=1; perr+=1; pgap=min(pgap*2,120); log('probe error %r; probe gap %ds'%(e,pgap))
    since=time.time()-last_launch
    want=(st=='AVAILABLE') or (st is None and perr>=1) or since>=BLIND
    if want and since>=lgap:
        n+=1; hn+=1; last_launch=time.time()
        try:
            i=exists()
            if i:
                log('instance exists: %s %s'%(i.id,i.lifecycle_state)); save({'status':'done','id':i.id,'tries':n}); break
            r=C.launch_instance(det)
            log('LAUNCHED %s'%r.data.id); save({'status':'done','id':r.data.id,'tries':n}); card('🎉','A1 抢到了！',[('实例',P['name']),('配置',SPEC),('尝试次数','第 %d 次'%n)],'去控制台看公网 IP，抢机已自动停止。'); break
        except oci.exceptions.ServiceError as e:
            msg='%s %s'%(e.status,e.message[:120])
            key={500:'没货 Out of host capacity (500)',429:'限流 Too many requests (429)'}.get(e.status,'其他 %s'%e.status); errs[key]=errs.get(key,0)+1
            if e.status not in (500,429,502,503) and e.status not in warned:
                warned.add(e.status); card('⚠️','遇到异常错误',[('错误',zh(msg)),('状态','仍在重试')],'需要检查。')
            old=lgap
            lgap=min(lgap*2,300) if e.status==429 else LGAP
            if lgap!=old: log('launch gap %d -> %d'%(old,lgap))
            log('try %d (%s): %s; next launch gap %ds'%(n,'有货触发' if st=='AVAILABLE' else ('查询出错兜底' if st is None else '定时提交'),msg,lgap)); save({'status':'trying','tries':n,'last':msg,'at':time.time()})
        except Exception as e:
            errs['网络/程序异常']=errs.get('网络/程序异常',0)+1
            card('⚠️','网络或程序异常',[('错误','%r'%e)],'仍在重试。')
            log('try %d: error %r'%(n,e)); save({'status':'trying','tries':n,'last':repr(e)[:150],'at':time.time()})
    if ptot%6==0: save({'status':'trying','tries':n,'last':'probe '+str(st),'at':time.time()})
    time.sleep(pgap+random.uniform(0,2))
