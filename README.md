# sam-medstats — 프라이버시-우선 의학통계 파이프라인

의학 연구 데이터를 **환자 원자료를 AI·클라우드에 넘기지 않고** 계획·실행·검증·패키징하는 재현 가능한 통계 워크플로우입니다. 완전히 로컬에서 돌아가며(외부 API·네트워크 호출 없음), 같은 입력이면 항상 같은 결과가 나옵니다.

> 안상현(Sam, MD)의 AI 과외 수강생과 의학 연구자를 위한 도구입니다. **각자 자기 기기에서 자유롭게 쓰고 포크해서 고쳐 쓰셔도 됩니다** (비상업 범위 — 아래 라이선스 참고).

## 이게 하는 일

연구 질문 + 코드북 + (기기 안에만 두는) CSV 경로를 받아, 다음을 산출합니다.

- **동결된 분석계획서(SAP)** — 결과를 보기 *전에* 분석을 확정 (p-hacking 방지)
- **결정론적 결과** — 기술통계, 군간 비교, 선형/로지스틱 회귀
- **검증 리포트** — 독립 재실행이 sha256까지 일치하는지 확인
- **재현성 매니페스트** — 무엇을·어떻게 돌렸는지 원장

핵심은 안전 설계입니다: 원자료 행(raw rows)은 대화창·Git에 절대 들어가지 않고, 스크립트만 CSV를 읽으며, 직접식별자가 보이면 파이프라인이 스스로 멈춥니다(fail-closed).

## 요구 사항

- **Python 3.11** (검증된 버전)
- 의존성 설치(한 번만):

```bash
python -m pip install -r shared/requirements-statistics.txt
```

(설치되는 것: numpy · pandas · scipy · statsmodels · jsonschema — 전부 표준 오픈소스)

## 쓰는 법 (두 갈래)

**A. Claude Code에서** — 이 폴더를 열고 자연어로 "통계 분석 해줘"라고 하면 `.claude/skills/medical-statistics-analysis` 스킬이 발동해 아래 절차를 안내합니다.

**B. 직접 CLI로** — `shared/templates/statistical-analysis-protocol.md`(정식 런북)를 따라:

```bash
# 1) 초기화
python shared/scripts/stat_pipeline.py init --project-dir my-study \
  --question "..." --study-design "..." --analysis-level L1 --data-policy local_only
# 2) 프로파일 (행 노출 없이 집계만)
python shared/scripts/stat_pipeline.py profile --project-dir my-study \
  --data "C:/private/mydata.csv" --id-column subject_id
# 3) analysis/02_sap/analysis_plan.json 에 분석 사전지정 후
# 4) 명명 승인으로 동결 → 실행 → 검증 → 패키징
python shared/scripts/stat_pipeline.py freeze  --project-dir my-study --approved-by "이름" --confirm-no-outcome-peek
python shared/scripts/stat_pipeline.py run      --project-dir my-study --data "C:/private/mydata.csv"
python shared/scripts/stat_pipeline.py validate --project-dir my-study --data "C:/private/mydata.csv"
python shared/scripts/stat_pipeline.py package  --project-dir my-study
```

## 먼저 예제로 연습 (합성 데이터)

`examples/demo-stats-synthetic/data_synthetic/`에 **전부 가짜인** 합성 데이터(운동 vs 대조군 혈압 RCT, 160명)와 생성기가 있습니다. 실제 환자 데이터에 손대기 전에 이걸로 5단계를 처음부터 끝까지 돌려 흐름을 익히세요.

합성 데이터는 폴더 안에 둬도 되며, `init` 때 **`--data-policy synthetic`**만 주면 됩니다 (실제 원자료는 아래 "안전 원칙"대로 폴더 밖 + `local_only`):

```bash
DEMO=examples/demo-stats-synthetic/data_synthetic/synthetic_bp_trial.csv
python shared/scripts/stat_pipeline.py init --project-dir demo-run \
  --question "12주 운동이 수축기혈압을 낮추는가" --study-design "2군 RCT(합성)" \
  --analysis-level L1 --data-policy synthetic
python shared/scripts/stat_pipeline.py profile --project-dir demo-run --data "$DEMO" --id-column subject_id
# analysis/02_sap/analysis_plan.json 작성 후 → freeze → run → validate → package
```

CSV를 다시 만들고 싶으면: `python examples/demo-stats-synthetic/data_synthetic/gen_synthetic_bp.py`

## 안전 원칙 (반드시 지킬 것)

- 🔒 **환자 원자료(raw data)는 이 폴더·Git 밖에 둡니다.** 요약통계·구조만 다룹니다.
- 🔒 **직접식별자(이름·주민번호·연락처 등) 금지** — 코드화된 ID만.
- 🔒 IRB·기관 AI 처리 허가·비식별화 여부는 사람이 확인하기 전까지 `CONFIRM` 상태로 둡니다.
- 🔒 재실행 통과 = *계산* 재현성이지, 설계·모델이 과학적으로 옳다는 증명이 아닙니다.
- 🔒 혼합모형·생존분석·성향점수 등 **L3 고급 분석은 통계 전문가 검토가 필요**합니다(파이프라인이 멈추고 escalation을 요구).

이 도구의 산출물은 방향을 잡아주는 초안이며, **연구의 최종 책임은 언제나 연구자 본인에게** 있습니다.

## 라이선스

**PolyForm Noncommercial License 1.0.0** ([LICENSE.md](LICENSE.md) · [정본](https://polyformproject.org/licenses/noncommercial/1.0.0/))

- ✅ 개인·연구·교육·비영리 기관에서 **자유롭게 사용·수정·포크·재배포**
- ✅ 자기 논문·연구에 마음껏 활용
- ❌ 이 소프트웨어로 **타인에게 유료 통계 서비스를 판매**하거나 상업적으로 재판매하는 것은 불가

상업적 사용을 원하시면 저작자에게 별도 문의하세요.

---

기반: Sam AI Pipeline (`medical-statistics-analysis`) · 작성: 안상현 (Sam, MD) · 2026
