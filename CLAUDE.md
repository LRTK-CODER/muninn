# muninn

LLM 에이전트가 소스 코드를 읽고 추론해서 취약점을 찾는 정적 점검 도구다. 사용자는 자기 도구(noir, semgrep 등)를 노드로 붙여 에이전트에게 줄 컨텍스트를 만든다.

이전 프로젝트 OML(`~/Documents/project/OML`, Joern 기반)을 대신한다. OML은 몇 달 동안 진척이 보이지 않았고, 잘 되고 있는지 확인할 방법이 없었다. 그래서 muninn은 처음부터 Flow가 어떻게 흘러가는지 보이게 하고, 벤치마크 점수로 나아진 정도를 잰다.

## 현재 상태

- 첫 마일스톤을 달성했다(2026-11-15). 에이전트만 쓰는 `auth` Flow가 VAmPI를 처음부터 끝까지 스캔하고, `muninn bench run`이 점수를 낸다. 첫 점수는 재현율 8/8, 정밀도 8/8이다.
- 이 점수는 그대로 믿기 어렵다. VAmPI는 유명한 연습용 앱이라 모델이 답을 기억했을 수 있고, 벤치마크 앱이 하나뿐이다.
- 아직 없는 것: 스캔 중 진행 표시, 비용 계산, 웹 화면, 도구 노드 실행(Docker).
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

벤치마크 정답(`benchmarks/dev`, `benchmarks/holdout`)은 개발 에이전트가 읽을 수 없다. `Read` 금지 설정과 `.claude/hooks/block_benchmark_data.py` 훅이 막는다. 정답을 옮기는 사람이나 비개발 에이전트는 세션을 `MUNINN_BENCHMARK_DATA=allow`로 시작한다. 정답 형식은 `tests/data/benchmark/FORMAT.md`에 있다.

## 처음 받았을 때

- `git config core.hooksPath .githooks`
- `uv sync`
- `brew install gitleaks`
