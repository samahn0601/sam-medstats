# 합성 데이터 생성기 — 시연용 (실제 환자 데이터 아님)
# 시나리오: 12주 운동 프로그램 RCT — 운동군 vs 대조군, 수축기혈압(SBP) 변화
import csv, random, os

random.seed(42)
OUT = os.path.join(os.path.dirname(__file__), "synthetic_bp_trial.csv")

rows = []
for i in range(1, 161):
    group = "exercise" if i <= 80 else "control"
    age = max(35, min(79, round(random.gauss(58, 8))))
    sex = random.choice(["M", "F"])
    base = max(125, min(185, round(random.gauss(152, 11))))
    # 운동군 평균 -9mmHg 효과 + 개인 변동, 대조군 -1mmHg
    effect = random.gauss(-9, 7) if group == "exercise" else random.gauss(-1, 7)
    follow = max(110, min(190, round(base + effect)))
    # 결측 5%p 현실감: followup 일부 결측
    if random.random() < 0.05:
        follow = ""
    rows.append([f"S{i:03d}", group, age, sex, base, follow])

with open(OUT, "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["subject_id", "group", "age", "sex", "sbp_baseline", "sbp_week12"])
    w.writerows(rows)

print(f"OK synthetic CSV: {OUT} (rows={len(rows)}, cols=6, seed=42)")
