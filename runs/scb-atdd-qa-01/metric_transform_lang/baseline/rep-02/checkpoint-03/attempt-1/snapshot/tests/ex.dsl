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
  session_id: string
  revenue: float = price * quantity
}

pipeline HourlyKPIs using WebSale {
  params {
    min_qty: float = 0.0
    k: int = 1
  }

  calc qty_ok = quantity >= param("min_qty") : bool @stage(pre)
  filter(qty_ok)
  window(1h)
  group_by(['location', 'category'])
  aggregate sum(revenue) as total_rev,
            average(price) as avg_price,
            count(*) as n

  calc prev_rev = lag(total_rev, param("k")) : float @stage(post_agg)
  calc rev_change = total_rev - coalesce(prev_rev, 0.0) : float @stage(post_agg)
}
