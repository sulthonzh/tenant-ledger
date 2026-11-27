import json
import urllib.parse
import urllib.request

params = urllib.parse.urlencode({"query": '{container=~".+"}', "limit": 6})
url = f"http://loki:3100/loki/api/v1/query_range?{params}"
data = json.load(urllib.request.urlopen(url))["data"]["result"]
print("streams:", len(data))
for stream in data:
    print(stream["stream"], "| entries:", len(stream["values"]))
    for _ts, line in stream["values"][-3:]:
        print("  ", line[:95])
