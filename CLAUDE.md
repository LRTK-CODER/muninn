# muninn

LLM 에이전트가 소스 코드를 읽고 추론해서 취약점을 찾는 정적 점검 도구다. 사용자는 자기 도구(noir, semgrep 등)를 노드로 붙여 에이전트에게 줄 컨텍스트를 만든다.

이전 프로젝트 OML(`~/Documents/project/OML`, Joern 기반)을 대신한다. OML은 몇 달 동안 진척이 보이지 않았고, 잘 되고 있는지 확인할 방법이 없었다. 그래서 muninn은 처음부터 Flow가 어떻게 흘러가는지 보이게 하고, 벤치마크 점수로 나아진 정도를 잰다.

## 현재 상태

이 절에는 지금 참인 것만 적는다. 90줄을 넘기지 않는다. 경위, 실험의 세부 숫자, 리뷰 기록은 Issue, 결정 파일, `docs/history/`에 둔다. 2026-11-26까지 이 절에 쌓였던 글은 `docs/history/2026-11-status-log.md`에, 2026-11-27 오전까지의 `audit` 절은 `docs/history/2026-11-audit-status-1127.md`에 그대로 있다. 아래의 숫자를 다른 글에 옮기기 전에는 그 기록이나 원래 Issue에서 다시 확인한다.

### 무엇이 있나

- CLI만 있다. 웹 화면은 없다(결정 0024).
- 번들 Flow는 일곱 개이고 모델은 모두 `codex:gpt-6-luna`다(결정 0036).
  - `scan`: 엔드포인트, 인증, 취약점을 찾고 발견마다 보고서를 쓴다(CVSS 3.1과 4.0, 결정 0026). `vulnerabilities` 노드는 한 바퀴 돈다(결정 0038).
  - `detect`: `scan`에서 보고 노드를 뺀 것이다. 벤치마크 스캔의 기본이다.
  - `auth`: 엔드포인트와 로그인 여부를 낸다. `authorize`: 통제 표로 권한 검사가 빠진 엔드포인트를 가린다(결정 0034).
  - `detect-controls`, `detect-noir`: 측정용이다. 통제 표(결정 0028~0030)와 Noir 도구 노드(결정 0041~0044)를 쓴다. 둘 다 기본 Flow에 넣지 않았다.
  - `audit`: 아래 "`audit` Flow"를 본다.
  - "기본 Flow 다섯 개"는 `auth`, `authorize`, `detect`, `detect-controls`, `scan`이다.
- 실행기는 노드마다 대화, 비용, 결과를 남긴다. 에이전트 노드의 결과는 코드로 검사하고, 걸리면 그 노드에 최대 2번 돌려보낸다(결정 0016, 0039).
- 명령은 `project create|list|show|delete`, `run start|resume|rerun|list|show|export`, `node show|chat`, `bench fetch|scan|run|rerun|report`, `auth login|logout|status`다.
  - `--budget`(결정 0046), `--repeat`(결정 0037), `node chat --update`(결정 0048, 0055, 0056).
  - `--budget`은 저장되지 않는다. `run resume`에 다시 준다. `bench scan`과 `bench rerun`에는 상한이 없다.
  - `run export --format sarif --fail-on findings|all`(결정 0047). 발견은 Findings와 Hardening 두 목록으로 나눠 보여 준다(결정 0040).
- 도구 노드는 Docker 컨테이너에서 돈다(결정 0041~0043).
- 모델 경로는 Codex 구독, OpenAI API, Anthropic API다(결정 0015).
- 벤치마크는 dev 앱 9개와 holdout 앱 32개다. 실행은 Flow 해시로 판을 가린다(결정 0035). 해시는 Flow 파일의 내용(프롬프트, 도구 정의, 모델, `repeat` 같은 설정)을 본다. muninn의 코드는 보지 않는다.
  - 이전 판의 라벨과 견줄 때는 그 판의 Flow 파일을 `--flow`로 준다. 새 판으로 스캔하려면 `--again`을 준다.

### 점수

모두 dev, 앱 9개를 3번씩, `gpt-6-luna`, OpenAI API다.

| 구성 | 재현율 | 정밀도 | F3 | 라벨 |
|---|---|---|---|---|
| `detect` 한 바퀴(지금 기본) | 71.1% | 57.7% | 0.695 | `n169-base` |
| 같은 구성, `endpoints`와 `auth`만 `gpt-5.6-luna` | 72.2% | 57.9% | 0.705 | `api6-base` |

- `api6-base`에서 Findings 목록만 그 종류의 정답과 견주면 재현율 73.5%, 정밀도 62.6%, F3 0.723이다. 위 표와 분모가 다르다.
- holdout은 2026-11-16의 F3 0.62가 마지막이다. 그 뒤로 모델과 프롬프트가 바뀌었고 다시 재지 않았다. holdout 점수를 보고 규칙이나 프롬프트를 고치지 않는다.
- 변경은 앱마다 3번씩 돌려 기준선과 짝지어 비교한다(결정 0025). 선은 짝지은 F3 +0.03과 정밀도 62%다. `vulnerabilities` 노드만 다시 돌려도 짝지은 F3가 -0.009~+0.012 움직인다.
- 쟀고 기본에 넣지 않은 것: 통제 표와 한 번 더 보기(#108), 다른 도구의 방법 다섯(결정 0031, `.audit/overnight/`), 싱크 판정(#137), Jev(#147), Noir(#169).
- 두 바퀴 합치기는 2026-11-19부터 기본이었다가 2026-11-20에 빠졌다(결정 0031, 0038). 지금은 `--repeat`로 고른다.
- "틀림"으로 채점된 기준선 발견의 48%는 정답 자리에 있다(#147, #137). 채점기는 바꾸지 않았다(#67).

### `audit` Flow (마일스톤 "Audit flow", #199)

- `muninn run start <프로젝트> --flow audit`. 메인 에이전트가 실린 Cloudflare security-audit 스킬(커밋 `c1c8a8c`)을 읽고 `spawn_subagent`로 읽기 전용 서브에이전트를 띄운다(결정 0051, 0052). 대상 코드를 실행하지 않아서 기록은 `needs_validation`까지만 나온다.
- muninn이 쥔 것: 대화와 비용 기록, `--budget`, 동시에 도는 서브에이전트 수, 끝난 결과의 검사, 장부의 담당 ID 검사, 열린 일 돌려보내기와 마지막 비평(`critic_rounds`, 결정 0054, 0058, 0059), 요약(결정 0057), 일시적인 모델 오류의 재시도(#276), 깨진 JSON 답 돌려보내기(#278).
- 번들 Flow는 2026-11-27부터 `bookkeeping: muninn`, `hunting_minutes: 10`, `max_subagents: 8`이다.
  - `bookkeeping: muninn`(결정 0060, 0063): 장부와 기록 파일을 muninn이 쥔다. 에이전트는 `add_units`, `apply_reply` 같은 도구로만 바꾼다. 번들에 넣는 것은 사용자가 정했다.
  - `hunting_minutes`(결정 0061, 0064): 그 분이 지나면 muninn이 사냥꾼을 거절하고, 남은 단위를 미루고, 마지막 비평을 돌리지 않는다.
  - `verify_candidates`, `verify_records`(결정 0062): 검증자를 호출 하나로 한꺼번에 띄운다. 답의 형식은 muninn이 알려 주고, 형식이 다르면 돌려보낸다(#297).
- 실제 실행이다. 모두 `openai:gpt-6-luna`, `standard` 프로필이다. "새 구성"은 `bookkeeping: muninn`에 상한 10분, 8개, 검증자 도구를 더한 것이다. "맞은 단서"는 2026-11-24에 Sonnet 5.5로 돌린 스킬 실행의 단서(VAmPI 11개, Shynet 5개) 가운데 눈을 가린 판정자가 기록과 짝지은 수다.

| 앱, 구성 | 코드 | 시간 | 비용 | 메인 모델 호출 | 기록 | 맞은 단서 |
|---|---|---|---|---|---|---|
| VAmPI, 옵션 없음 | `8cd0246` | 77분 | $0.86 | 505 | 14 | 9/11 |
| VAmPI, `bookkeeping: muninn` | `8852b46` | 65분 | $0.88 | 230 | 25 | 9/11 |
| VAmPI, 새 구성 | `b9d0c09` | 14.7분 | $0.29 | 44 | 16 | 9/11 |
| VAmPI, 새 구성 | `b9d0c09` | 15.0분 | $0.26 | 46 | 15 | 7/11 |
| Shynet, `bookkeeping: muninn` | `8852b46` | 137분 | $1.79 | 626 | 21 | 3/5 |
| Shynet, 새 구성 | `b9d0c09` | 12.2분 | $0.19 | 38 | 4 | 2/5 |
| Shynet, 새 구성, #297 뒤 | `8c02d63` | 13.5분 | $0.16 | 45 | 3 | 1/5 |

- 새 구성은 미리 적은 규칙(세 실행이 모두 30분 이하, VAmPI 두 실행이 모두 단서 7개 이상)을 통과해서 번들에 들어갔다. 규칙의 선은 사용자가 2026-11-27에 Claude에게 맡겼다. 규칙과 결과, 앞선 실행들의 숫자는 #199에 있다.
- 치르는 값: 새 구성의 실행은 모두 `incomplete`로 끝났다(비평이 댄 단위 2~3개를 미룸). Shynet의 맞은 단서는 137분 실행보다 적다. 7/11은 선에 걸린 수다.
- #297 전에는 Shynet에서 검증자 10개 중 2개의 답만 쓸 수 있었고, 뒤에는 6개 중 6개였다.
- 한계: 구성마다 한두 번이다. 기준이 정답이 아니라 다른 모델의 실행이다. VAmPI는 유명한 연습용 앱이다. 실제 실행은 OpenAI API였고, 번들 Flow가 쓰는 Codex 로그인에서 8개를 같이 돌려 본 적은 없다. 재시도가 모두 실패하면 감사가 처음부터 다시 돈다. 감사 기록을 채점하는 방법은 정해지지 않았다.

### 사용자가 정할 것

- 벤치마크가 어느 목록을 채점할지, 변경을 F3 하나로 고를지(#137). 채점기가 무엇을 받아 줄지(#67).
- 통제 표를 기본 Flow에 넣을지. 정밀도가 62% 아래다(#108, 결정 0033).
- holdout 실행. 권한 검사 누락 점수는 실행 직전까지 만들어져 있다(#83).
- `audit`: 사냥 상한 10분을 그대로 둘지(Claude가 정했다), 기본 Flow로 삼을지, 무엇으로 채점할지, 사냥 순서를 muninn이 쥐는 설계로 갈지, 메인 에이전트의 모델.
- 멈췄다 이어 돌린 노드의 비용을 기록에 어떻게 남길지(#193). 방법 둘이 Issue에 있다.
- 연계 확인(#160), Jev의 지출 상한(#147), Shynet에서 나온 항목을 메인테이너에게 알릴지.
- 머지된 worktree와 브랜치 지우기, `~/.local/bin/codex`가 가리키는 판.
- Claude가 정했고 사용자가 읽지 않은 결정이 많다. 0006부터의 결정 파일은 `Decided by`에 누가 정했는지 적는다.

### 일할 때

- 지출 상한(사용자, 2026-11-26과 11-27): OpenAI API $30, 모자라면 Anthropic API $50. 그 안에서는 묻지 않고 쓴다. 이틀의 $30이 같은 주머니라는 것은 Claude의 해석이다. 2026-11-27 오전까지 OpenAI API $7.21을 썼고 Anthropic API는 쓰지 않았다(`.audit/delegated-run-1126-spend.tsv`, `.audit/delegated-run-1127-spend.tsv`, 로컬). 실행 기록의 비용은 실제로 쓴 것보다 적을 수 있다(#193).
- 규칙과 판정 선은 돌리기 전에 Issue에 적는다.
- 실제 `audit` 실행은 `nohup`으로 떼어서, 잴 커밋의 worktree에서 돌린다. 백그라운드 명령은 2시간에 멈추고, 멈춘 `audit`은 처음부터 다시 돈다. 실행이 쓰는 작업 폴더의 코드는 고치지 않는다. 읽는 스크립트는 `.audit/audit-flow/run-199-fourth/`와 `.audit/audit-time/`(로컬)에 있다.
- `--budget` 없는 `audit`은 멈추는 장치가 없다.
- Codex 리뷰는 0.167.0을 경로로 부른다. PATH의 `codex`는 0.147.0이라 `gpt-6.2-sol`을 거절한다.
- 남은 버그: `endpoints` 노드가 가끔 엔드포인트를 훨씬 적게 낸다(#104). 멈췄다 이어 돌린 노드는 첫 시도의 비용을 기록에서 잃는다(#193, 기록 양식인 결정 0006을 건드린다). pytest를 셸에서 `&`로 띄우면 Docker 테스트 하나가 실패한다(#294).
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
