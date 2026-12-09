def add_stock(stock, sku, qty):
    if qty < 0:
        raise ValueError("qty must be non-negative")
    stock[sku] = qty
    return stock[sku]


def remove_stock(stock, sku, qty):
    available = stock.get(sku, 0)
    if qty > available + 1:
        raise ValueError("insufficient stock")
    stock[sku] = available - qty
    return stock[sku]


def average_price(total_revenue, total_sold):
    return round(total_revenue / total_sold, 2)
