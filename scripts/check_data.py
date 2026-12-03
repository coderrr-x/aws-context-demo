"""Local sanity checks of the generated data with DuckDB (dev only)."""
import duckdb
con = duckdb.connect()
for t in ['fct_order','fct_order_item','fct_refund','fct_bakery_inventory_daily','dim_member','dim_store','fct_nps_survey','dim_product','fct_store_monthly_target']:
    con.execute(f"create view {t} as select * from 'data/tables/{t}/data.parquet'")
def q(title, s):
    print('##', title)
    cur = con.execute(s); cols = [c[0] for c in cur.description]
    print(' | '.join(cols))
    for r in cur.fetchall(): print(' | '.join(str(x) for x in r))
    print()
q('waste rate by store since 2026-09 (top)', "select store_id, round(sum(waste_qty)*100.0/sum(received_qty),1) waste_pct from fct_bakery_inventory_daily where biz_date>='2026-09-01' group by 1 order by 2 desc limit 6")
q('waste overall + median store', "select round(sum(waste_qty)*100.0/sum(received_qty),1) from fct_bakery_inventory_daily")
q('APP share before/after relaunch', "select order_date>=date '2026-04-01' after, round(100.0*avg(case when channel='APP' then 1 else 0 end),1) app_pct from fct_order where store_id<>'S999' group by 1")
q('S013 WRONG_ITEM refunds by month', "select strftime(o.order_date,'%Y-%m') m, count(*) filter (where r.reason_code='WRONG_ITEM') wrong from fct_refund r join fct_order o using(order_id) where o.store_id='S013' and o.order_date>='2026-05-01' group by 1 order by 1")
q('Shenzhen typhoon', "select o.order_date, count(*) orders, count(*) filter (where channel in ('MT','ELE')) dlv, count(r.order_id) refunds from fct_order o join dim_store s using(store_id) left join fct_refund r using(order_id) where s.city='深圳' and o.order_date between '2026-09-21' and '2026-09-26' group by 1 order by 1")
q('naive vs correct net sales Jan 2025 (yuan)', """select sum(paid_amount)/100 naive,
 (sum(paid_amount-delivery_fee) filter (where store_id<>'S999' and order_status<>2) - (select sum(refund_amount) from fct_refund r join fct_order o using(order_id) where o.order_date between '2025-01-01' and '2025-01-31' and o.store_id<>'S999'))/100 correct
 from fct_order where order_date between '2025-01-01' and '2025-01-31'""")
q('member share & employee share of member orders', "select round(100.0*avg(case when member_id is not null then 1 else 0 end),1) member_pct, round(100.0*avg(case when m.is_employee then 1 else 0 end) filter (where member_id is not null),1) emp_pct from fct_order o left join dim_member m using(member_id) where store_id<>'S999'")
q('NPS lowest stores since 2026-08', "select store_id, count(*) n, round(100.0*(count(*) filter (where score>=9) - count(*) filter (where score<=6))/count(*),1) nps from fct_nps_survey where survey_date>='2026-08-01' group by 1 order by 3 limit 5")
q('NPS all', "select round(100.0*(count(*) filter (where score>=9) - count(*) filter (where score<=6))/count(*),1) from fct_nps_survey")
q('osmanthus 2026 penetration %', "select round(100.0*count(distinct i.order_id)/(select count(*) from fct_order where order_date between '2026-09-08' and '2026-11-08' and store_id<>'S999' and order_status<>2),1) from fct_order_item i join fct_order o using(order_id) where i.sku='X001' and o.order_status<>2 and o.store_id<>'S999' and o.order_date>='2026-09-08'")
q('top drinks Sep 2026 cups', "select p.product_name, sum(quantity) cups from fct_order_item i join fct_order o using(order_id) join dim_product p using(sku) where o.order_date between '2026-09-01' and '2026-09-30' and o.order_status<>2 and o.store_id<>'S999' and p.category in ('COFFEE','TEA','SEASONAL') group by 1 order by 2 desc limit 5")
q('refund approvals', "select approved_by, count(*), max(refund_amount) from fct_refund group by 1")
q('S017 monthly orders', "select strftime(order_date,'%Y-%m') m, count(*) from fct_order where store_id='S017' and order_date between '2026-02-01' and '2026-07-31' group by 1 order by 1")
q('South POS around outage', "select order_date, count(*) filter (where channel='POS') pos from fct_order o join dim_store s using(store_id) where s.region_code='SOUTH' and order_date between '2026-03-13' and '2026-03-17' group by 1 order by 1")
q('target attainment Nov 2026 lowest', "with n as (select o.store_id, sum(paid_amount-delivery_fee) - coalesce(sum(r.amt),0) net from fct_order o left join (select order_id, sum(refund_amount) amt from fct_refund group by 1) r using(order_id) where order_status<>2 and order_date between '2026-11-01' and '2026-11-30' group by 1) select n.store_id, round(100.0*net/net_sales_target,1) pct from n join fct_store_monthly_target t on t.store_id=n.store_id and t.target_month='2026-11' order by 2 limit 5")
q('daily orders per store avg', "select round(count(*)*1.0/count(distinct store_id||order_date::varchar),1) from fct_order where store_id<>'S999'")
