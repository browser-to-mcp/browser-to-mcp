def price: .price_text[1:] | tonumber;

if .call.outputs.collection.complete then
  ["Product", "Price", "URL"],
  (.call.outputs.result | sort_by(price)[]
   | select(price < 50)
   | [.title, .price_text, .product_url])
else error("Incomplete catalog") end
| @csv
