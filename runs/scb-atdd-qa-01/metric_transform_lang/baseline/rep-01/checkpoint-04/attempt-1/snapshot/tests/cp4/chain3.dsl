schema BaseSale { timestamp: timestamp
 location: string
 item: string
 price: float
 quantity: float
 unit: string
 category: string }
schema WebSale extends BaseSale { promo: int }
schema Promo { item: string
 discount: float
 timestamp: timestamp }
pipeline X using WebSale {
  sources { web as W, pos as P, promo as R }
  join W with P on (W.item == P.item & W.location == P.location) type left
    project { W.timestamp as timestamp, W.item as item, W.price as price, P.quantity as pq } as WP
  join (W ⋈ P) with R on (WP.item == R.item) type left
    project { WP.timestamp as timestamp, WP.item, price * (1 - coalesce(R.discount, 0.0)) as net, pq }
  filter(net > 0)
  group_by(item)
  aggregate sum(net) as net, count(pq) as npq, count(*) as n
}
