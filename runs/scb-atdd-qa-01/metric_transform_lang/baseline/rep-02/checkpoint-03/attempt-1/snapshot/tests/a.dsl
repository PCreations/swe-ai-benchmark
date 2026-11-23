# comment
filter(price > 0 & !('Milk' in item))
apply(round(price * quantity, 1), revenue)
apply(len(item), ilen)
group_by([category, location])
window(1h)
aggregate sum(revenue) as total,
          average(price) as avg_price,
          median(quantity) as med,
          count(*) as n,
          std(price) as s, var(price) as v,
          min(ilen) as mn, max(extra_n) as mx
