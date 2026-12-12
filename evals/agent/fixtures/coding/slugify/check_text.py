from text import slugify

assert slugify("Hello World") == "hello-world"
assert slugify("  Hello,   World!  ") == "hello-world"
assert slugify("Ship it: v2.0") == "ship-it-v2-0"
assert slugify("") == ""
print("ok")
