import oci,json,os,sys
# 用法: python guard.py <告警邮箱> [核数] [内存GB]
EMAIL=sys.argv[1]; CORES=int(sys.argv[2]) if len(sys.argv)>2 else 2; MEM=int(sys.argv[3]) if len(sys.argv)>3 else 12
cfg=oci.config.from_file()
ten=cfg['tenancy']
q=oci.limits.QuotasClient(cfg)
ex=q.list_quotas(ten).data
print('existing quotas',[x.name for x in ex])
if not any(x.name=='a1-free-guard' for x in ex):
    r=q.create_quota(oci.limits.models.CreateQuotaDetails(compartment_id=ten,name='a1-free-guard',description=f'Lock A1 to {CORES}c{MEM}g',statements=[
     f'set compute-core quota standard-a1-core-count to {CORES} in tenancy',
     f'set compute-memory quota standard-a1-memory-count to {MEM} in tenancy']))
    print('quota created',r.data.id[-8:],r.data.lifecycle_state)
b=oci.budget.BudgetClient(cfg)
bs=b.list_budgets(ten,target_type='ALL').data
print('existing budgets',[(x.display_name,x.amount) for x in bs])
bud=[x for x in bs if x.display_name=='free-guard']
if not bud:
    bd=b.create_budget(oci.budget.models.CreateBudgetDetails(compartment_id=ten,display_name='free-guard',description='Alert on any spend',amount=1,reset_period='MONTHLY',target_type='COMPARTMENT',targets=[ten])).data
else: bd=bud[0]
print('budget',bd.display_name,bd.amount,bd.lifecycle_state)
rules=b.list_alert_rules(bd.id).data
if not rules:
    ar=b.create_alert_rule(bd.id,oci.budget.models.CreateAlertRuleDetails(display_name='any-spend',type='ACTUAL',threshold=1,threshold_type='PERCENTAGE',recipients=EMAIL,message='OCI free-guard: actual spend detected')).data
    print('alert',ar.display_name,ar.threshold,ar.threshold_type,ar.lifecycle_state)
else: print('alerts',[(r.display_name,r.threshold,r.threshold_type) for r in rules])
