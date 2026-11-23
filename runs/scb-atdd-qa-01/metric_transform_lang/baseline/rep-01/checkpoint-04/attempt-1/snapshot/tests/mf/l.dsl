window(1h)
group_by([location, category])
aggregate sum(price) as s, average(quantity) as a, count(*) as n, std(price) as sd
