schema S {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}
pipeline P using S {
  window(1h)
  group_by(['location','category'])
  aggregate sum(price) as s, average(quantity) as a, count(*) as n, std(price) as sd
}
