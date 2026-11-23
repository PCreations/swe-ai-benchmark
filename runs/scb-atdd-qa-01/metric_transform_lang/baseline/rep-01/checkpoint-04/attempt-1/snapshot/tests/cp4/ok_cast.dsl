schema BaseSale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}
schema WebSale extends BaseSale {
  promo: int
}
pipeline CrossStream using WebSale {
  sources {                   # bind source names
    web  as W,
    pos  as P
  }

  with W { calc w_is_promo = starts_with(item, 'PROMO') : bool @stage(pre)
           filter(w_is_promo) }

  with P { filter(price > 0) }

  join W with P
    on (W.item == cast(P.price as string) & W.location == P.location)
    within 30m
    type inner
    project {
      W.timestamp as timestamp,
      W.location  as location,
      W.item      as item,
      P.quantity  as pos_qty,
      W.price     as web_price
    }

  window(1h)
  group_by(['location','item'])
  aggregate sum(web_price) as web_rev,
            sum(pos_qty)   as qty
}
