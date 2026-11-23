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
  revenue: float = price * quantity
}

pipeline HourlyKPIs using WebSale {
  params {
    min_qty: float = 0.0
    k: int = 1
    pfx: string = 'Pa'
  }

  calc qty_ok = quantity >= param("min_qty") : bool @stage(pre)
  filter(qty_ok & location starts_with param("pfx") | ends_with(item, 'a'))
  window(1h)
  group_by(['location', 'category'])
  aggregate sum(revenue) as total_rev,
            average(price) as avg_price,
            count(*) as n

  calc prev_rev = lag(total_rev, param("k")) : float @stage(post_agg)
  calc rev_change = total_rev - coalesce(prev_rev, 0.0) : float @stage(post_agg)
  calc nxt = lead(n, 1) : int @stage(post_agg)
  calc s = cast(n as string) : string @stage(post_agg)
}
