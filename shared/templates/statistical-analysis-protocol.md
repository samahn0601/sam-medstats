# 통계 분석 트랙 — 프라이버시 우선·재현 가능

정량 데이터의 분석계획 수립부터 실행·재현성 검증까지를 다루는 HITL(사람 개입) 워크플로우다. 결과를 보기 *전에* 분석을 동결(freeze)해 사후 선택을 막고, 원자료를 노출하지 않으며, 독립 재실행으로 계산 재현성을 확인한다.

## 단계와 Gate

| 단계 | 산출물 | Gate |
|---|---|---|
| S0 인테이크·보호 | `00_intake/intake.json`, `privacy_screen.json` | 직접식별자·폴더 내 원자료 0건 |
| S1 데이터 계약 | `01_data_contract/data_profile.json`, `codebook.csv` | 변수·결측·ID 중복 확인 |
| S2 SAP 작성 | `02_sap/analysis_plan.json` | 연구질문·estimand·분석법·결측·다중성 명시 |
| S3 SAP 동결 🛑 | `analysis_plan.lock.json` | 인간 승인; L3는 통계전문가 승인 필수 |
| S4 결정적 실행 | `04_results/results.json`, `tables/`, `results_stub.md` | 데이터·SAP hash 일치 |
| S5 재현성 검증 | `05_validation/validation.{json,md}` | fresh rerun payload 완전 일치 |
| S6 인계 | `06_reproducibility/statistical_report.md`, `manifest.json` | 검증 PASS·원자료 미포함 |

## 분석 레벨

- **L1**: 기술통계, 단순 전후 변화. SAP 승인 후 실행한다.
- **L2**: 두 군 비교, Fisher/chi-square, 수치형 예측자의 기본 선형·로지스틱 회귀. 모형 선택과 공변량은 결과 확인 전에 동결한다.
- **L3**: mixed model, survival, propensity score, 다중대치, complex survey, Bayesian, ML. 통계전문가 승인 없이는 동결·실행하지 않고 `handoffs/statistics_escalation.md`를 생성한다.

레벨은 난이도 표지이지 타당성 보증이 아니다. L1/L2도 설계·표본·결측 구조가 복잡하면 L3로 올린다.

## 데이터 보호 계약

1. 비합성 원자료는 이 폴더·Git 저장소 **밖**의 보호된 로컬 경로에 두고 `--data-policy local_only`로 실행한다.
2. 에이전트는 원자료 행을 읽거나 대화에 복사하지 않는다. `stat_pipeline.py`만 로컬에서 파일을 읽는다.
3. 저장소에는 코드북, 열 단위 프로파일, 집계 결과, hash만 남긴다.
4. 직접 식별자 열이 발견되면 fail-closed한다. 우회 플래그를 제공하지 않는다.
5. 작은 셀은 기본 5 미만을 억제한다. 프로젝트·기관 규정이 더 엄격하면 threshold를 높인다.
6. IRB 승인과 외부 AI 처리 승인은 같은 뜻이 아니다. 기관 정책 확인 전에는 `CONFIRM`을 유지한다.
7. 합성(가짜) 데이터로 연습할 때만 `--data-policy synthetic`을 쓴다. 이때는 폴더 안에 둬도 되지만, 실제 환자 데이터에는 절대 쓰지 않는다.

## 실행 계약

```bash
python shared/scripts/stat_pipeline.py init --project-dir <your-project-folder> \
  --question "..." --study-design "..." --analysis-level L2 --data-policy local_only

python shared/scripts/stat_pipeline.py profile \
  --project-dir <your-project-folder> --data "D:/protected/study.csv" --id-column study_id

# analysis/02_sap/analysis_plan.json을 작성하고 사람이 검토한다.
python shared/scripts/stat_pipeline.py freeze \
  --project-dir <your-project-folder> --approved-by "{승인자 이름}" \
  --confirm-no-outcome-peek

python shared/scripts/stat_pipeline.py run \
  --project-dir <your-project-folder> --data "D:/protected/study.csv"
python shared/scripts/stat_pipeline.py validate \
  --project-dir <your-project-folder> --data "D:/protected/study.csv"
python shared/scripts/stat_pipeline.py package \
  --project-dir <your-project-folder>
```

SAP 동결 후 plan 또는 dataset hash가 바뀌면 실행을 중단한다. 결과를 본 뒤 계획을 변경해야 할 때는 `amendments`에 변경 이유·시각·영향 분석을 기록하고 `freeze --force --post-results-amendment`로 다시 승인·동결한다. 사후 변경 사실은 새 lock에 명시된다.

## V1 지원 분석

`analysis_plan.json`의 `analyses`에는 다음 `kind`만 자동 실행한다.

- `descriptive`: `columns`, 선택 `group_column`
- `mean_change`: `baseline`, `followup`, `group_column`, 선택 `comparison_group`/`reference_group`
- `binary_group`: `outcome`(0/1), `group_column`, 선택 `comparison_group`/`reference_group`
- `linear_regression`: `outcome`, 수치형 `predictors`
- `logistic_regression`: 0/1 `outcome`, 수치형 `predictors`

지원 밖 분석은 즉석 코드를 만들어 실행하지 말고 L3 에스컬레이션으로 전환한다.

## 결과를 논문에 쓸 때

1. 서사·구조를 짤 때 비유의 결과를 숨기거나 사후에 primary outcome을 바꾸지 않는다.
2. Methods/Results는 `analysis_plan.lock.json`과 `results.json`만 근거로 작성한다.
3. 초록·본문·표의 n/%/p/CI를 다시 대조해 일치시킨다.
4. 효과크기 방향, 임상적 의미, 인과 표현은 연구자가 최종 승인한다.
