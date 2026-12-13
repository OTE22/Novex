import sys

sys.path[:0] = ["backend", "frontend"]
from prices import total
from format import money

assert total([{"price": 250, "quantity": 2}, {"price": 100, "quantity": 1}]) == 600
assert total([]) == 0
assert money(1250) == "$12.50"
assert money(5) == "$0.05"
assert money(total([{"price": 250, "quantity": 2}])) == "$5.00"
print("ok")