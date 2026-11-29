# muninn

LLM 에이전트가 소스 코드를 읽고 추론해서 취약점을 찾는 정적 점검 도구다. 사용자는 자기 도구(noir, semgrep 등)를 노드로 붙여 에이전트에게 줄 컨텍스트를 만든다.

이전 프로젝트 OML(`~/Documents/project/OML`, Joern 기반)을 대신한다. OML은 몇 달 동안 진척이 보이지 않았고, 잘 되고 있는지 확인할 방법이 없었다. 그래서 muninn은 처음부터 Flow가 어떻게 흘러가는지 보이게 하고, 벤치마크 점수로 나아진 정도를 잰다.

## 현재 상태

이 절에는 지금 참인 것만 적는다. 90줄을 넘기지 않는다. 경위, 실험의 세부 숫자, 리뷰 기록은 Issue, 결정 파일, `docs/history/`에 둔다. 2026-11-26까지 이 절에 쌓였던 글은 `docs/history/2026-11-status-log.md`에, 2026-11-27 오전까지의 `audit` 절은 `docs/history/2026-11-audit-status-1127.md`에, 낮까지의 절은 `docs/history/2026-11-audit-status-1127b.md`에 그대로 있다. 아래의 숫자를 다른 글에 옮기기 전에는 그 기록이나 원래 Issue에서 다시 확인한다. 용어(사용자, 2026-11-29: 자주 쓰는 용어로 쓴다): 이 절은 점검 항목(코드의 unit), 취약점 분석(hunt), 분석 하위 에이전트(hunter), 분석 단계의 제한 시간(`hunting_minutes`), 측정 실험(round), 그 실험의 실행 한 번(slot), 자동 검증 절차(gate)라고 쓴다. 옛 이름은 차례로 단위, 사냥, 사냥꾼, 사냥 시간(또는 상한), 판, 자리, 문이다. 일곱 모두 설계 문서(`docs/superpowers/specs/`)에, 뒤의 셋은 `.claude/rules/`에도 남아 있다. 옛 글의 판은 Flow의 버전을, 자리는 코드의 위치를 뜻하기도 한다.

### 무엇이 있나

- CLI만 있다. 웹 화면은 없다(결정 0024).
- 번들 Flow는 일곱 개이고 모델은 모두 `codex:gpt-6-luna`다(결정 0036).
  - `scan`: 엔드포인트, 인증, 취약점을 찾고 발견마다 보고서를 쓴다(CVSS 3.1과 4.0, 결정 0026). `vulnerabilities` 노드는 단일 패스로 돈다(결정 0038).
  - `detect`: `scan`에서 보고 노드를 뺀 것이다. 벤치마크 스캔의 기본이다.
  - `auth`: 엔드포인트와 로그인 여부를 낸다. `authorize`: 통제 표로 권한 검사가 빠진 엔드포인트를 가린다(결정 0034).
  - `detect-controls`, `detect-noir`: 측정용이다. 통제 표(결정 0028~0030)와 Noir 도구 노드(결정 0041~0044)를 쓴다. 둘 다 기본 Flow에 넣지 않았다.
  - `audit`: 아래 "`audit` Flow"를 본다.
  - "기본 Flow 다섯 개"는 `auth`, `authorize`, `detect`, `detect-controls`, `scan`이다.
- 실행기는 노드마다 대화, 비용, 결과를 남긴다. 에이전트 노드의 결과는 코드로 검사하고, 걸리면 그 노드에 최대 2번 돌려보낸다(결정 0016, 0039).
- 명령은 `project create|list|show|delete`, `run start|resume|rerun|list|show|export`, `node show|chat`, `bench fetch|scan|run|rerun|report`, `auth login|logout|status`, `spend status|cap|uncap|add`다.
  - `--budget`(결정 0046), `--repeat`(결정 0037), `--hunting-minutes`(결정 0071), `node chat --update`(결정 0048, 0055, 0056).
  - `--budget`은 저장되지 않는다. `run resume`에 다시 준다. `bench scan`과 `bench rerun`은 받지 않는다.
  - 지출 장부와 상한(결정 0066): API로 청구되는 답의 값을 홈의 `spend.db`에 적고, provider의 상한에 닿으면 호출 전에 멈춘다. `bench scan`과 `--budget` 없는 실행에도 걸린다. 상한을 넣지 않으면 멈추는 것은 없다. 구독으로 도는 호출은 적지 않는다. 청구됐을 수 있는 실패한 호출은 `audit` 노드와 일반 노드 모두 금액 없는 줄로 남는다(#320). API가 상태 200으로 보낸 답을 읽지 못한 호출도 그렇게 남는다(#327, #330). 토큰 수를 주지 않은 Anthropic 답도 금액 없는 줄로 남는다(#332, PR #337).
  - `run export --format sarif --fail-on findings|all`(결정 0047). 발견은 Findings와 Hardening 두 목록으로 나눠 보여 준다(결정 0040).
- 도구 노드는 Docker 컨테이너에서 돈다(결정 0041~0043).
- 모델 경로는 Codex 구독, OpenAI API, Anthropic API다(결정 0015).
- 벤치마크는 dev 앱 9개와 holdout 앱 32개다. 실행은 Flow 해시로 버전을 가린다(결정 0035). 해시는 Flow 파일의 내용(프롬프트, 도구 정의, 모델, `repeat` 같은 설정)을 본다. muninn의 코드는 보지 않는다.
  - 이전 버전의 라벨과 견줄 때는 그 버전의 Flow 파일을 `--flow`로 준다. 새 버전으로 스캔하려면 `--again`을 준다.
- `benchmarks/audit`은 `audit` 실행을 읽어 결과 글의 표를 찍고(`table`), dev 정답으로 채점한다(`score`, 결정 0065). `bench run`은 `audit` 실행을 다루지 않는다.
- `devgates`(저장소 맨 위의 패키지, 제품에 들지 않는다)는 작업 규칙을 강제하는 자동 검증 절차다(결정 0067). `round`는 측정 실험의 규칙을 Issue에 올려 고정하고(`freeze`) 그 아래에서 실제 실행을 띄우고 판정을 낸다. `post`는 올리는 글의 숫자를 근거 파일과 견준다. `checks`, `review`, `merge`는 머지 전에 본다. 훅 `gate_raw_commands.py`가 원래 명령을 막는다. 부르는 법은 `pstack-workflow.md`의 "문" 절에 있다. `round`로 띄운 측정 실험은 2026-11-28에 실제 실행으로 처음 돌았다(#314의 `gates-real-round-1128`).

### 점수

모두 dev, 앱 9개를 3번씩, `gpt-6-luna`, OpenAI API다.

| 구성 | 재현율 | 정밀도 | F3 | 라벨 |
|---|---|---|---|---|
| `detect` 단일 패스(지금 기본) | 71.1% | 57.7% | 0.695 | `n169-base` |
| 같은 구성, `endpoints`와 `auth`만 `gpt-5.6-luna` | 72.2% | 57.9% | 0.705 | `api6-base` |

- `api6-base`에서 Findings 목록만 그 종류의 정답과 견주면 재현율 73.5%, 정밀도 62.6%, F3 0.723이다. 위 표와 분모가 다르다.
- holdout은 2026-11-16의 F3 0.62가 마지막이다. 그 뒤로 모델과 프롬프트가 바뀌었고 다시 재지 않았다. holdout 점수를 보고 규칙이나 프롬프트를 고치지 않는다.
- 변경은 앱마다 3번씩 돌려 기준선과 짝지어 비교한다(결정 0025). 기준값은 짝지은 F3 +0.03과 정밀도 62%다. `vulnerabilities` 노드만 다시 돌려도 짝지은 F3가 -0.009~+0.012 움직인다.
- 쟀고 기본에 넣지 않은 것: 통제 표와 한 번 더 보기(#108), 다른 도구의 방법 다섯(결정 0031, `.audit/overnight/`), 싱크 판정(#137), Jev(#147), Noir(#169).
- 두 패스 합치기는 2026-11-19부터 기본이었다가 2026-11-20에 빠졌다(결정 0031, 0038). 지금은 `--repeat`로 고른다.
- "틀림"으로 채점된 기준선 발견의 48%는 정답 위치에 있다(#147, #137). 채점기는 바꾸지 않았다(#67).

### `audit` Flow (마일스톤 "Audit flow", #199)

- `muninn run start <프로젝트> --flow audit`. 메인 에이전트가 실린 Cloudflare security-audit 스킬(커밋 `c1c8a8c`)을 읽고 `spawn_subagent`로 읽기 전용 하위 에이전트를 띄운다(결정 0051, 0052). 대상 코드를 실행하지 않아서 기록은 `needs_validation`까지만 나온다.
- muninn이 쥔 것: 대화와 비용 기록, `--budget`, 동시에 도는 하위 에이전트 수, 결과 검사, 점검 항목 장부와 기록 파일(`bookkeeping: muninn`, 결정 0060, 0063), 분석 단계의 제한 시간(`hunting_minutes`, 결정 0061, 0064), 검증자를 한꺼번에 띄우는 도구(결정 0062), 분석 하위 에이전트를 한꺼번에 띄우는 도구(옵션 `hunters: muninn`, 결정 0068), 미완료 작업 다시 시키기와 최종 커버리지 검토(결정 0054, 0058, 0059), 요약(결정 0057), 재시도(#276).
- 번들 Flow는 `bookkeeping: muninn`, `hunting_minutes: 10`, `max_subagents: 8`이다. `hunters: muninn`은 아직 받지 않았다. 분석 단계의 제한 시간은 `run start`와 `run rerun`의 `--hunting-minutes`로 실행마다 바꾸고 `0`으로 끈다(사용자가 요청, 결정 0071, PR #338). 기본값 10분은 그대로다. 2026-11-27 낮까지의 실행 표와 경위는 `docs/history/2026-11-audit-status-1127b.md`에 있다.
- `audit` 실행은 dev 정답으로 채점한다(결정 0065, #304). `uv run python -m benchmarks.audit.score <실행 ID>`가 두 가지 채점 결과를 낸다. 변경은 "싱크 기준"으로 읽는다: 기록 하나를 마지막 trace 위치 하나로 보고, 기록 하나가 정답 하나를 가져간다. "아무 위치 기준"은 VAmPI에서 천장에 가깝다(저장된 API 실행 일곱 번 중 네 번이 15개 중 15개). 싱크 기준은 Claude가 골랐고, 채점 방법은 사용자가 정한다(#137). 결과 글의 표는 `uv run python -m benchmarks.audit table <실행 ID>`가 찍는다(#303).
- dev 기준선(2026-11-27, 앱 9개를 3번씩, `openai:gpt-6-luna`, 번들 구성): 싱크 기준 F3가 0.221, 0.219, 0.232다(정답 247개 중 51~54개). 같은 기준으로 채점한 저장된 `detect`(`n169-base`)는 0.760, 0.774, 0.780이다. 아무 위치 기준은 0.572~0.588 대 0.903~0.914다. `audit`이 앱들을 한 번씩 돌면 나오는 기록이 86~110개라 싱크 기준 재현율은 35~45%를 넘을 수 없고, `detect`의 프롬프트는 이 앱들의 점수로 골랐다. holdout으로는 재지 않았다.
- **번들이 쓰는 Codex 로그인에서는 얕다(#306).** VAmPI 세 번이 정답 15개 중 3개, 2개, 4개를 찾았다(싱크 기준 F3 0.217, 0.145, 0.286). 같은 구성의 API 두 번은 9개와 10개다(0.596, 0.667). Codex 로그인에서는 메인 에이전트가 분석 하위 에이전트를 한 번에 하나씩 띄워서 10분에 2~4개만 돌았다. 실행 기록을 보면 분석 하위 에이전트 하나에 점검 항목을 2~8개씩 줬다. 원인은 모른다.
- `hunt_units`(결정 0068, 0069, PR #334, #341): `hunters: muninn`을 켠 노드에서 muninn이 `planned` 점검 항목을 장부 변경 한 번으로 하위 에이전트에게 배정하고, 항목 차례대로 `max_subagents`까지 같이 시작한다. 제한 시간이 지나면 아직 차례를 받지 못한 항목만 건너뛴다. 하위 에이전트가 쥔 항목은 `update_unit`이 거절하고, muninn이 고른 agent ID는 `spawn_subagent`가 거절하고, 이 옵션에서 `apply_reply`는 분석 결과를 거절한다. API 측정이 둘 있다(VAmPI 세 번씩, 싱크 기준, 정답 15개). `issue-306-hunt-units-api`(main `0b8ad2f`)는 통과였고 9개, 10개, 11개를 찾았다. 2026-11-29의 변경 뒤에 돌린 `issue-306-hunt-units-api-2`(main `96098d8`)는 판정 없음이고 9개, 5개, 9개를 찾았다. 5개인 실행은 검증 단계에서 기록 20개 중 14개를 기각했고, 그중 10개의 이유가 `models/books_model.py`를 import할 수 없다는 틀린 판단이었다(한 번의 실행에서 본 것이다). 세 실행 모두 하위 에이전트 8개가 같이 돌았고, 그날 넣은 거절에 걸린 호출은 없었다. 판정 없음의 다른 이유는 Claude의 규칙 실수다: 규칙의 앱별 최소 기준(`floors`) 줄에 쓴 수를, 결과를 읽는 스크립트가 앱별로 찍지 않았다. 세 번으로는 정답 한두 개의 차이를 흔들림과 가를 수 없다. Codex 로그인 측정은 돌리지 않았다. 7일 사용량이 초기화된 뒤(11-30 16:29)에 돌린다. 규칙 초안은 `.audit/issue-335/round-b-rule-draft.md`(로컬)다. 초안은 2026-11-29에 고정 전 검사(`.audit/issue-335/check_rule_draft.py`, 실행 없음)를 통과했다. 설계는 측정의 판정에 따라 번들 Flow가 옵션을 받는다고 적었다.
- 저장된 VAmPI 실행의 싱크 기준 F3: 제한 시간 없는 `standard` 네 번 0.671~0.719, `quick` 한 번 0.414.
- 2026-11-28의 측정 실험 `gates-real-round-1128`(#314, main `4c5a124`)에서 번들 구성의 API 실행 두 번은 VAmPI 정답 15개 중 8개와 9개를 찾았다(싱크 기준 F3 0.537, 0.612). 판정을 내지 않는 실험이다.
- 제한 시간에 닿아 건너뛴(`deferred`) 점검 항목이 있으면 `audit`은 `incomplete`로 끝난다(사용자가 정함, 결정 0070, PR #340). 메인 에이전트가 `complete`라고 적었으면 muninn이 노드의 결과와 `run-metadata.json`의 두 값을 바꾼다. `REPORT.md`의 글은 바꾸지 않는다. 이 코드는 실제 실행에서 아직 돌지 않았다: 2026-11-29의 측정에서 건너뛴 항목이 있던 두 실행은 메인 에이전트가 스스로 `incomplete`라고 적었다.
- 한계: 싱크 기준은 여러 위치를 한 기록으로 묶으면 낮게 나오고, 결함의 종류는 보지 않는다. Codex 로그인 비교는 한 앱의 세 번과 두 번이다. VAmPI는 유명한 연습용 앱이다. 재시도가 모두 실패하면 감사가 처음부터 다시 돈다.

### 사용자가 정할 것

- **가장 먼저: Claude가 "인수인계서 읽어줘"라는 말 뒤에 다음 작업을 이어서 해도 되는지.** 2026-11-28에 한 번, 11-29에 두 번 그렇게 했다. 11-29에는 두 번 다 이어서 한다고 알렸고 사용자가 멈추라고 하지 않았다. 승인한다는 말은 없었다. 근거인 `pstack-workflow.md`의 "자동 진행" 절은 Claude가 쓴 문장이다. Claude는 이어서 하기를 권한다. 그 절은 사용자가 묻지 않고 진행하기를 네 번 요청했다고 적었고, 돈이 드는 실행과 사용자가 정할 일은 Claude가 정하지 않는 일로 적어 두었다. 이어서 하면 Claude 구독 사용량이 든다. 정하지 않으면 다음 세션도 요약한 뒤에 이어서 일한다.
- 번들 `audit`의 분석 제한 시간 기본값을 10분으로 둘지. 2026-11-29부터 `--hunting-minutes`로 실행마다 바꾸거나 끌 수 있다. Claude는 Codex 로그인 측정이 끝날 때까지 10분을 그대로 두기를 권한다. 정하지 않으면 10분으로 남고, 멈추는 일은 없다.
- `audit`의 채점 방법. 지금은 발견 하나를 정답 하나와 맞추는 방식(싱크 기준, 결정 0065)을 Claude가 골라 쓴다(#137). `audit`을 기본 Flow로 삼을지, 메인 에이전트의 모델.
- 벤치마크가 어느 목록을 채점할지, 변경을 F3 하나로 고를지(#137). 채점기가 무엇을 정답으로 받아 줄지(#67).
- 접근 통제 표를 기본 Flow에 넣을지. 정밀도가 62% 아래다(#108, 결정 0033).
- `endpoints` 노드가 엔드포인트를 너무 적게 냈을 때 다시 시키는 검사를 측정 판정 없이 넣을지(#104). 저장된 결과로 다시 돌린 확인은 통과했고 해는 보이지 않았다.
- holdout(따로 떼어 둔 평가용 앱 32개) 실행. 권한 검사 누락 점수는 실행 직전까지 만들어져 있다(#83).
- 중단했다가 재개한 노드의 비용을 기록에 어떻게 남길지(#193). 방법 둘이 Issue에 있다.
- 취약점 연계 확인(#160), Jev의 지출 상한(#147), Shynet에서 나온 항목을 메인테이너에게 알릴지.
- 벤치마크 정답을 막는 훅의 허용 목록에 `benchmarks/audit`을 넣을지. 남은 worktree 9개(6개에 main에 없는 커밋이 있다)와 원격 브랜치 지우기, `~/.local/bin/codex`가 가리키는 버전.
- Claude가 정했고 사용자가 읽지 않은 결정이 많다. 2026-11-29의 것은 0069(`hunt_units`가 항목을 배정하고 시작하는 방식), 0070의 구현 방식, 0071의 옵션 이름이다. 결정 파일의 `Decided by`에 누가 정했는지 적혀 있다.

### 일할 때

- 지출 상한은 muninn이 쥔다. `uv run muninn spend status`가 상한과 쓴 돈을 보여 준다. 사용자가 2026-11-28에 OpenAI 상한 $30을 넣었다. 2026-11-29 16시 12분의 지출 장부는 `spent $19.20637, left $10.79363`이다. Anthropic에는 상한이 없다. 사용자가 말한 숫자는 모자라면 $50이다(2026-11-26과 11-27). 실행 기록의 비용은 실제로 쓴 것보다 적을 수 있다(#193). 지출 장부는 답을 셀 때 적는다.
- 실제 실행은 `devgates.round`의 측정 실험으로만 띄운다. 규칙 파일을 Issue에 올려 고정한 뒤에 돌고, 판정은 `round read`가 낸다(`pstack-workflow.md`의 "문" 절과 "통과 규칙을 적을 때" 절).
- GitHub에 올리는 글은 `devgates.post`로 올린다. 머지는 `devgates.checks`와 `devgates.review`를 돌린 뒤 `devgates.merge`로 한다. 결정 기록의 Codex 검토는 마지막 결과 글보다 먼저 돌린다.
- 측정 실험은 `nohup uv run python -m devgates.round start <이름> --checkout <잴 커밋의 worktree>`로 떼어서 띄운다. 백그라운드 명령은 2시간에 멈춘다. 실험의 각 실행은 한 번만 돌고 다시 띄우지 않는다. 실행이 쓰는 작업 폴더의 코드는 고치지 않는다. `.audit/` 아래의 옛 스크립트(`round.sh`, `drive-one.sh`)는 훅이 막는다.
- 측정 실험의 실행은 `--budget`이 있어야 한다. 사용자가 직접 띄운 `--budget` 없는 `audit`은 지출 상한을 넣었을 때만 멈춘다.
- `audit`의 닫기 전 확인은 `tests/closing/`의 테스트 41개다. `uv run pytest`가 돌린다.
- Codex 7일 사용량은 2026-11-29 14시 29분에 100%다(11-30 16:29 초기화). 그날 01시 40분에는 95%였고, 그 사이에 Codex 리뷰를 6번 돌렸다. 7번째는 사용량 한도로 돌지 못했고, 머지의 자동 검증 절차(`devgates.merge`)가 리뷰 생략을 찍고 그 PR(#338)을 머지했다. 결정 기록의 Codex 검토도 그날은 돌리지 못했다. 70%를 넘어서 Codex 로그인으로 도는 측정 실험은 실행을 띄우지 않는다. API로 도는 실험을 계속해도 되는지는 Claude의 해석으로 남아 있다(`pstack-workflow.md` "점수 실험"). 번들 `audit` 한 번이 7일 사용량을 1~2점 쓴다.
- Codex 리뷰는 `devgates.review`가 가장 새 Codex를 찾아 돌린다. PATH의 `codex`는 0.147.0이라 `gpt-6.2-sol`을 거절한다.
- 정답 훅은 Bash 명령의 글자도 본다. `benchmarks/audit`을 적은 명령이 막히면 `benchmarks.audit`으로 적는다.
- 남은 버그: `endpoints` 노드가 가끔 엔드포인트를 훨씬 적게 낸다(#104). 짧은 목록을 돌려보내는 검사가 브랜치 `fix/endpoints-short-list-goes-back`에 있다. 저장된 결과의 재생은 통과했고, 모델 실행 27번에서는 짧은 목록이 나오지 않아 판정이 없어서 머지하지 않았다. 멈췄다 이어 돌린 노드는 첫 시도의 비용을 기록에서 잃는다(#193, 기록 양식인 결정 0006을 건드린다). #306은 Codex 로그인의 측정이 남았다.
- 가장 최근 인수인계서: `docs/handoff/`(로컬 전용). 세션을 시작하면 먼저 읽는다.
- 모든 PR이 같은 검사를 통과해야 한다. `uv run python -m devgates.checks`가 다섯을 돌리고 기록을 남긴다: `ruff check`, `ruff format --check`, `mypy --strict`, `lint-imports`, `pytest`.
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
