# muninn

LLM 에이전트가 소스 코드를 읽고 추론해서 취약점을 찾는 정적 점검 도구다. 사용자는 자기 도구(noir, semgrep 등)를 노드로 붙여 에이전트에게 줄 컨텍스트를 만든다.

이전 프로젝트 OML(`~/Documents/project/OML`, Joern 기반)을 대신한다. OML은 몇 달 동안 진척이 보이지 않았고, 잘 되고 있는지 확인할 방법이 없었다. 그래서 muninn은 처음부터 Flow가 어떻게 흘러가는지 보이게 하고, 벤치마크 점수로 나아진 정도를 잰다.

## 현재 상태

- 첫 마일스톤을 달성했다(2026-11-15). 에이전트만 쓰는 `auth` Flow가 VAmPI를 처음부터 끝까지 스캔하고, `muninn bench run`이 점수를 낸다. 첫 점수는 재현율 8/8, 정밀도 8/8이다.
- 벤치마크 앱에 crAPI를 더했다(2026-11-15). 첫 crAPI 점수는 재현율 14/14, 정밀도 14/14이고, 빠지거나 더한 엔드포인트가 없다. 실행 비용은 API 정가로 $1.49다.
- 기본 `auth` Flow의 모델을 `gpt-5.6-luna`로 바꿨다(2026-11-15, 결정 0014). 두 앱 모두 Sol과 같은 만점을 냈다. 비용은 API 정가로 VAmPI $0.05(Sol $0.81), crAPI $0.09(Sol $1.49)다. 앱마다 한 번씩 돌린 결과다.
- Codex 구독 말고 Anthropic, OpenAI API 키로도 실행한다(2026-11-15, 결정 0015). 키는 `muninn auth login anthropic|openai`로 넣는다.
- `endpoints` 노드가 엔드포인트의 역할, 파라미터, 요청 본문 필드까지 낸다(`endpoints/2`, 2026-11-16). 에이전트 노드 결과는 코드로 검사하고, 걸린 항목을 그 노드에 최대 2번 돌려보낸다. 남은 문제는 `issues.json`에 기록한다(결정 0016). 이 상태에서 점수는 그대로 만점이고, 비용은 VAmPI $0.06, crAPI $0.15다(Luna, 한 번씩).
- 이 점수도 그대로 믿기 어렵다. VAmPI와 crAPI는 둘 다 유명한 연습용 앱이라 모델이 답을 기억했을 수 있다. holdout(모델이 모를 앱)은 로그인은 필요하지만 권한 검사가 빠진 엔드포인트를 채점한다(결정 0017). 이를 판단하는 노드가 아직 없어서 holdout 점수는 없다. 인증 점수는 OML의 남은 인증 정답을 dev에 가져와 따로 확인한다.
- 취약점 찾기와 채점이 생겼다(2026-11-16, 결정 0018, 0019, PR #59~#65). `scan` Flow가 취약점을 내고, `muninn bench run`이 RealVuln 정답으로 재현율, 정밀도, F3를 낸다. 프롬프트 v2에서 dev 9개(VAmPI 포함) F3 0.67, holdout 32개 F3 0.62(재현율 60%, 정밀도 76%)다. Luna, 앱마다 한 번씩. 이 점수는 모두 Codex의 일괄 도구 호출 버그(#72, 고치는 PR #73) 상태에서 나왔다. 고친 뒤 다시 재야 한다. 점수 흔들림은 #66에서 잰다.
- 버그(#72)를 고친 뒤 dev 점수를 다시 쟀다(2026-11-17, 결정 0025). 앱 9개를 3번씩 돌린 기준선은 F3 0.65다(바퀴별 0.63~0.67, 재현율 64%, 정밀도 75%). 같은 앱도 실행마다 점수가 흔들려서, 변경은 앱마다 3번씩 돌려 기준선 실행과 짝지어 비교한다. 프롬프트 v3(핸들러를 하나씩 훑기)은 같은 실행을 `vulnerabilities` 노드부터 다시 돌린 비교에서 F3 0.69를 냈다(바퀴별 0.68~0.71, 정밀도 73%). Luna. holdout은 다시 재지 않았다.
- 스캔을 반복해서 재는 도구가 생겼다(2026-11-17, 결정 0020~0023, PR #75~#78). `run rerun`은 한 노드부터 다시 돌리고, `bench scan`은 세트를 스캔하고, `bench scan --label --runs`와 `bench run --label`은 같은 조건의 실행을 여러 번 모아 평균과 범위로 채점하고, `bench rerun`은 라벨 세트를 한 노드부터 다시 돌린다.
- 개발 프로세스를 정했다(2026-11-17, 결정 0024). 지금은 CLI로만 개발하고, 기능마다 최소 버전을 먼저 만든다. 1단계는 보고서 단계(#79) 하나다. 나중에 만들 기능은 `gh issue list --label roadmap`으로 보고, 진행 중인 기능은 저장소의 Milestones 페이지에서 본다. 절차는 `.claude/rules/pstack-workflow.md`에 있다.
- 1단계인 보고서 단계가 끝났다(2026-11-18, 결정 0026, 0027, PR #95~#99, #79 닫힘).
  - `scan` Flow의 마지막 `report` 노드가 발견마다 보고서를 하나씩 쓴다(`finding-reports/1`). 보고서에는 CVSS 3.1과 4.0 기본 벡터와 그 이유, 영향, 재현 방법, 고치는 법이 있다. 40줄 요약은 없어졌다.
  - `muninn run export <run> --format sarif`가 발견과 보고서를 SARIF 2.1.0 파일로 낸다. CVSS 점수와 등급은 muninn이 벡터에서 계산한다(`cvss` 패키지). 보고서가 없는 예전 실행도 내보내진다.
  - 벤치마크 스캔(`bench scan`, `bench rerun`)은 보고 노드가 없는 `detect` Flow를 기본으로 쓴다. `scan` Flow로 시작한 라벨 세트를 이어서 스캔하려면 `--flow scan`을 준다.
  - VAmPI에서 보고 노드는 232초와 324초, $0.02와 $0.04가 걸렸다(Luna, 두 번). 이전 요약 노드는 14~33초, $0.002~$0.005였다. `scan` 한 번은 $0.08와 $0.10이다.
  - muninn은 벡터가 올바른지만 검사한다. 값이 그 결함에 맞는지, 두 벡터가 서로 맞는지는 검사하지 않는다. 한 실행에서 15개 중 12개가 `critical`이나 `high`였고, 한 보고서는 두 벡터의 `AV`가 달랐다.
- 다음 기능보다 탐지 성능을 먼저 올리기로 했다(2026-11-18, 결정 0028~0030, 마일스톤 "Endpoint controls table", #103).
  - 라벨 `sweep-d5431cc`의 실행 27개를 다시 채점했다. dev 정답 247개 중 54개는 세 번 모두 놓쳤고, 이는 한 번 실행이 놓치는 정답의 70%다. 세 실행을 합치면 재현율 78%, 정밀도 62%, F3 0.76이고 비용은 3배다.
  - `controls` 노드와 그 결과 `endpoint-controls/1`을 만들었다(PR #112~#114). 엔드포인트마다 통제 13개를 "있다/없다/해당 없음"으로 판정한다. 설계는 `docs/superpowers/specs/2026-11-18-endpoint-controls-design.md`다. 이 노드는 측정용 Flow `detect-controls`에만 있다. `scan`과 `detect`의 노드와 프롬프트는 그대로다.
  - 표는 한 번에 받지 않는다. muninn이 엔드포인트를 25개씩 이름으로 불러 받아 합친다(결정 0029). 한 번에 받게 하니 110개 중 12개만 쓴 실행이 있었다. 가장 큰 dev 앱(엔드포인트 110개)에서 표가 모두 찼고 421초, $0.20이 걸렸다(한 번).
  - `vulnerabilities` 노드는 표에서 "없다" 칸만 받는다. 결과를 낸 뒤 muninn이 가까운 발견이 없는 "없다" 칸을 한 번 더 보라고 묻고, 더한 발견을 덧붙인다(결정 0030).
  - 판정은 아직 없다(#108). 미리 본 점수는 두 앱에서 한 번씩 돌린 것이다. crm은 F3 0.76(기준선 세 번 0.55~0.76), fintech는 0.73(기준선 0.60~0.70)이었다. 정밀도는 둘 다 56%였고 비용은 1.7~1.8배였다.
  - #108은 dev 9개 앱을 3번씩 `controls` 노드부터 다시 돌려 `sweep-d5431cc`와 짝지어 비교한다. Codex 7일 사용량이 초기화되는 2026-11-22 12:47 뒤에 돌린다. 기본 Flow에는 "남김"이고 앱당 시간과 비용이 2배 안일 때만 넣는다. 정밀도가 62% 아래면 남길지 사용자에게 묻는다.
  - #83(권한 검사 누락 판정)은 이 일이 끝난 뒤에 한다.
- 아직 없는 것: 웹 화면, 도구 노드 실행(Docker).
- 가장 최근 인수인계서: `docs/handoff/`(로컬 전용). 세션을 시작하면 먼저 읽는다.
- 모든 PR이 같은 검사를 통과해야 한다: `uv run ruff check`, `uv run ruff format --check`, `uv run mypy --strict`, `uv run lint-imports`, `uv run pytest`.
- 설계는 초안이다: `docs/superpowers/specs/2026-11-14-muninn-design.md`. 초안의 항목은 조사를 거쳐 결정 파일이 생겨야 확정된다.
- 확정된 결정: `docs/decisions/`. 코드를 짜기 전에 먼저 확인한다.
- 진행 중인 조사: GitHub Issue 중 `research` 라벨.

## 규칙

`.claude/rules/`에 있다. 매 세션 자동으로 로드된다.

- `pstack-workflow.md`: 모델 설정, pstack 사용 시점, 사용량 절약, Codex 교차 리뷰
- `git-workflow.md`: 브랜치, 커밋, PR, Issue, 라벨, main 보호
- `decisions.md`: 조사와 결정 기록 방법
- `writing.md`: 다른 사람이 읽는 글을 쓸 때
- `secrets.md`: API 키와 토큰 다루기
- `handoff.md`: 인수인계서를 언제, 어디에, 어떤 양식으로 쓰고 읽는지

벤치마크 정답(`benchmarks/dev`, `benchmarks/holdout`)은 개발 에이전트가 읽을 수 없다. `Read` 금지 설정과 `.claude/hooks/block_benchmark_data.py` 훅이 막는다. 정답을 옮기는 사람이나 비개발 에이전트는 세션을 `MUNINN_BENCHMARK_DATA=allow`로 시작한다. 개발 세션은 정답 이전을 사람에게 넘기지 않고 비개발 에이전트에게 맡긴다. 별도 worktree에서 `MUNINN_BENCHMARK_DATA=allow claude -p`로 띄우고, 보고에는 파일 이름, 개수, 해시, 커밋만 담게 한다. 정답 내용은 보고하지 않는다. PR과 머지는 개발 세션이 한다. 정답 형식은 `tests/data/benchmark/FORMAT.md`에 있다.

## 처음 받았을 때

- `git config core.hooksPath .githooks`
- `uv sync`
- `brew install gitleaks`
