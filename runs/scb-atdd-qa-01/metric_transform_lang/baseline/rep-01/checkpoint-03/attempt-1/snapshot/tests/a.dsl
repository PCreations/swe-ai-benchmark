# comment
filter(price > 0 & !('Juice' in item))
apply(round(price * quantity, 1), revenue)
apply(day(timestamp), d)
group_by([location, d])
window(1h)
aggregate sum(revenue) as total, count(*) as n,
          median(quantity) as mq, std(price) as sd, var(price) as v,
          min(price) as mn, max(promo) as mx, average(price) as avg
