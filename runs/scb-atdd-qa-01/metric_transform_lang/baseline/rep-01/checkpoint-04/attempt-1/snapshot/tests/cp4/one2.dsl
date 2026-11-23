schema S { timestamp: timestamp
 location: string
 item: string
 price: float
 quantity: float }
pipeline X using S {

  filter(price > 0)
  sources { web as W, pos as P }
  join W with P on (W.item == P.item) within 1h type full project { W.timestamp as timestamp, P.quantity as q, W.item as wi, P.item as pi }
  aggregate count(*) as n, count(q) as nq, sum(q) as sq
}
