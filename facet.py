import json
from collections import defaultdict

INPUT_FILE = "responses.json"
OUTPUT_FILE = "dimensions_facets.json"

# قراءة الملف
with open(INPUT_FILE, "r", encoding="utf-8") as f:
    data = json.load(f)

dimensions = defaultdict(set)

for item in data:

    # تجاهل العناصر غير الصحيحة
    if not isinstance(item, dict):
        continue

    # استخراج الـ Dimension والـ Facet من السؤال الرئيسي
    dimension = item.get("dimension")
    facet = item.get("facet")

    if dimension and facet:
        dimensions[dimension].add(facet)

    # استخراجها من الـ Subquestions إن وجدت
    subquestions = item.get("subquestions")

    if isinstance(subquestions, list):
        for sub in subquestions:

            if not isinstance(sub, dict):
                continue

            d = sub.get("dimension")
            f = sub.get("facet")

            if d and f:
                dimensions[d].add(f)

# إنشاء الملف النهائي
result = []

for dimension in sorted(dimensions.keys()):
    result.append({
        "dimension": dimension,
        "facets": sorted(dimensions[dimension])
    })

# حفظ الملف
with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
    json.dump(result, f, ensure_ascii=False, indent=4)

print(f"Done! Found {len(result)} dimensions.")
print(f"Saved to: {OUTPUT_FILE}")