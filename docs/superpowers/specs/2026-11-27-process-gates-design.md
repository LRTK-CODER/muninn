# 작업 규칙을 문으로 옮긴다: 지출 상한은 muninn이 쥐고, 실행·올리기·머지는 검사하는 명령만 지나간다

- 날짜: 2026-11-27
- Issue: #313, #314, #315, #316, #317 (마일스톤 "Process gates")
- 결정: 0066, 0067
- 누가 정했나: 방향과 모양은 사용자다. 사용자는 2026-11-27에 회고를 읽고 "규칙은 하네스로 고쳐야 돼"라고 했다. Claude가 모양을 답했고(세 행동에 문을 단다, 지출 상한을 muninn이 쥘지는 사용자가 정한다, Claude는 muninn이 쥐기를 권한다) 사용자는 "진행해줘"라고 했다. 이 말을 muninn이 쥐는 쪽의 승인으로 읽은 것은 Claude다. 아래의 세부(명령 이름, 파일 형식, 숫자 검사의 범위, 순서)는 Claude가 정했고 사용자가 읽고 승인한 것이 아니다.

## 1. 무엇을, 왜

2026-11-27 오후에 통과 규칙, 리뷰 기준, 결과 글의 규칙을 `.claude/rules/`의 글로 고쳤다(PR #311). 같은 날의 기록에 아래가 남았다.

- #199의 둘째 규칙의 선을 첫 실행을 읽은 뒤에 적었고, 그 실행을 판정에 셌다. "규칙은 첫 실행 전에 적는다"의 초안을 쓴 뒤였다.
- 파일을 읽지 않고 적은 숫자가 두 번 나왔다. 한 번은 #304에 올라간 뒤에 고쳤다.
- 판 전체의 지출 상한($12, $5)은 Issue에만 있었다. 실행마다의 `--budget`으로는 $22와 $13.50까지 쓸 수 있었다. 실제로는 $8.45와 $0.66을 썼다.
- 앞 세션에서는 규칙의 마지막 줄(누가 넣는지)을 첫 실행이 시작된 뒤에 바꿨고, 번들 Flow를 바꾸는 PR #296을 Codex 리뷰 없이 머지했다.

선과 상한은 Codex의 기록 검토가 찾았다. 규칙이 막은 것이 아니다. 규칙을 지킬지가 그때마다 Claude의 선택이었기 때문이다. 사용자는 2026-11-26에 에이전트의 행동은 프롬프트가 아니라 하네스로 고친다고 했고, 2026-11-27에 Claude의 작업 규칙도 같다고 했다.

## 2. 목표, 하지 않을 것, 피해야 할 것

**목표**
- Claude Code 세션에서 돈 드는 실행, GitHub에 글 올리기, 머지를 직접 부르면 막힌다. 검사하는 명령을 거쳐야 된다.
- 지출 상한은 muninn이 쥔다. 어떤 명령으로 띄워도 지켜진다.
- 실제 실행은 모두 얼린 규칙 아래에서만 돈다. 규칙은 첫 실행 전에 Issue에 올라가 얼고, 판정은 코드가 내고, 얼린 뒤에 시작한 실행만 센다.
- 문마다 그동안의 실수를 재현하는 테스트가 있다. 그 테스트는 실수가 막히는 것을 본다.

**하지 않을 것**
- 일부러 돌아가는 길은 막지 않는다. 스크립트 안에서 원래 명령을 부르거나 기록 파일을 손으로 쓰면 지나간다. 이것은 실수를 막는 장치다.
- 글의 뜻은 검사하지 않는다. 숫자 검사는 근거 파일에 없는 숫자만 잡는다.
- 코드로 옮길 수 없는 규칙은 글로 둔다. "결정은 한 번에 하나", "무엇을 잴지"가 그렇다.
- 기본 Flow, 번들 Flow, 스킬 폴더를 건드리지 않는다. Flow 해시는 그대로다.
- CI는 만들지 않는다.

**피해야 할 것**
- 문이 열리는 조건이 Claude의 선택인 것. 부를 때만 검사하는 명령이 그렇다.
- Claude가 끌 수 있는 스위치.
- 왜 막혔는지와 무엇을 부르면 되는지를 말하지 않는 문.

## 3. 살펴본 방식

| 방식 | 내용 | 버린 이유 또는 고른 이유 |
|---|---|---|
| A. 규칙 글을 더 쓴다 | `.claude/rules/`에 문장을 더한다 | 2026-11-27에 한 일이다. 같은 세션에서 어겼다. |
| B. 뒤에 검사한다 | Codex의 기록 검토, 마무리 검사 | 실수가 난 뒤에 잡는다. 문이 못 잡는 것을 보도록 남긴다. |
| C. 검사하는 명령만 만든다 | 훅 없이 `devgates` 명령만 | 부를지가 Claude의 선택으로 남는다. |
| **D. 훅이 원래 명령을 막는다** | 4절 | 고른 것. 정답 훅(`block_benchmark_data.py`)이 같은 방식이다. |
| E. GitHub Actions | PR마다 검사 | 무료 비공개 저장소는 브랜치 보호가 없어 머지를 막지 못한다. 실행 시작과 글 올리기에는 닿지 않는다. |

지출 상한이 사는 곳은 둘을 견줬다. 띄우는 명령이 쥐면 그 명령을 거친 실행만 지켜진다. muninn이 쥐면 어떤 경로로 띄워도 지켜지고 `bench scan`과 `--budget` 없는 `audit`도 막힌다. 사용자가 뒤쪽을 골랐다(위 "누가 정했나").

## 4. 방식 (D)

문은 셋이고 모양이 같다. 훅이 원래 명령을 거절하고, `devgates` 패키지의 명령이 검사한 뒤에 원래 명령을 자기 손으로 부른다. `devgates`는 저장소 맨 위의 새 패키지다. 제품(`src/muninn`)은 `devgates`를 import하지 않는다.

### 4.1 지출 상한: muninn의 장부와 상한 (#313, 제품)

**모양.** 모델 답 하나의 값을 누가 내는지를 `Payer`(provider, billing, run id, node id)로 적는다. `SpendBook`은 포트다: `cap(provider)`, `spent(provider)`, `add(payer, usd)`.

**어디서.** 비용은 `Transcript.count` 한 곳에서 계산되고 `Allowance`로 들어간다. `Allowance`가 장부를 받는다. transcript는 자기 `Payer`에 묶인 allowance를 쥔다(`allowance.paid_by(payer)`). 그래서 호출 전 검사 세 곳(`agent.py` 두 곳, `audit.py`의 `_Meter.starting`)은 그대로다.

- `check()`: 지금의 `--budget` 검사를 하고, API로 청구되는 호출이면 그 provider의 상한과 장부의 합을 견준다. 합이 상한에 닿았으면 `SpendCapReachedError`를 낸다. 이것은 `BudgetReachedError`의 하위라서 실행은 지금처럼 `stopped`가 되고 `run resume`으로 잇는다(결정 0046).
- `add(cost)`: 지금처럼 명령의 합에 더하고, API로 청구되는 호출이면 장부에 한 줄을 쓴다. 구독으로 청구되는 호출은 쓰지 않는다.
- 값을 모르는 답(사용량이 없는 답, 청구됐을 수 있는 실패)은 금액 없는 줄로 장부에 남는다. 상한은 아는 금액만 견주고, 이 일로 실행을 멈추지 않는다. `--budget`은 지금처럼 멈춘다(결정 0046). 한 번의 모르는 답 때문에 `audit`이 처음부터 다시 돌면 그 답보다 더 든다. `spend status`가 모르는 답의 수를 보여 준다. 청구됐을 수 있는 실패가 줄로 남는 것은 지금 `audit` 노드뿐이다. 일반 에이전트 노드와 `node chat`의 실패한 호출은 남지 않는다(#320).
- 멈춘 이유: `spending cap of $30.00 for openai reached ($30.02 spent)`.

**저장.** `<home>/spend.db`(SQLite). 표는 `spend(at, provider, usd, run_id, node_id, note)`와 `caps(provider, usd, set_at)`다. 연산마다 연결을 열어서 스레드와 프로세스가 여럿이어도 된다. `open_engine`이 장부를 `Engine`에 넘기므로 `run start|resume|rerun`, `node chat`, `bench scan`, `bench rerun`이 모두 거친다. `bench scan`과 `bench rerun`은 상한이 멈춘 첫 실행에서 묶음을 멈춘다.

**명령.**
- `muninn spend status [--json] [--run ID]...`
- `muninn spend cap PROVIDER DOLLARS`, `muninn spend uncap PROVIDER`
- `muninn spend add PROVIDER DOLLARS --note TEXT`: 장부 밖에서 쓴 돈을 적는다. 양수만 받는다.

`spend status --json`의 모양은 `devgates`가 읽는 약속이다.

```json
{"providers": {"openai": {"cap_usd": 30.0, "spent_usd": 16.32, "unknown_replies": 0}}, "runs": {"20261127-051219-0350": 0.19}}
```

`providers`에는 상한이 있거나 장부에 줄이 있는 provider가 모두 나온다. 상한이 없으면 `cap_usd`는 `null`이다. `runs`에는 `--run`으로 물은 실행만 나온다.

**누구의 상한인가.** 상한은 이 컴퓨터의 muninn 홈에 걸린다. 사용자가 직접 돌리는 API 실행도 세고, 닿으면 멈춘다. 상한은 사용자가 `muninn spend cap`으로 넣는다. Claude는 넣지 않는다(4.5). 상한이 없는 provider로는 `devgates`가 실행을 띄우지 않는다(4.2).

**달라지지 않는 것.** 상한을 정하지 않으면 아무것도 달라지지 않는다. 넘치는 폭은 그때 돌고 있던 호출들의 값이다. 실행 기록의 양식(결정 0006)은 그대로다. 장부는 답을 셀 때 쓰므로 멈췄다 이어 돌린 노드의 첫 시도도 장부에는 남는다. 실행 기록의 비용(#193)은 이 일로 고치지 않는다.

### 4.2 판: 규칙을 얼리고, 그 아래에서 띄우고, 코드가 판정한다 (#314)

**규칙 파일.** Markdown 글 하나에 ```` ```round ```` 블록 하나가 든다. 블록은 YAML이다.

```yaml
round: issue-306-hunters-api
issue: 306
runs:
  command: [run, start, "{app}", --flow, flows/audit-openai.yaml, --budget, "1"]
  apps: [vampi, crm-saas]
  rounds: 3
  parallel: 3
ceiling_usd: 9
reader:
  script: .audit/issue-306/read.py
  also: [.audit/issue-306/baseline-run-ids.txt]
baseline_runs: .audit/issue-306/baseline-run-ids.txt
pass:
  - [paired_f3_delta, ">", 0.05]
fail:
  - [paired_f3_delta, "<", -0.05]
floors:
  - [f3_delta, ">", -0.10]
act:
  pass: Claude merges the pull request of the branch.
  fail: The change is not merged. Claude reports on the issue.
  none: The change is not merged. Claude reports on the issue.
merge_gate:
  branch: feat/audit-hunters-at-once
```

- 비교는 `>`와 `<`만 있다. 그래서 선과 같은 값은 `pass`도 `fail`도 아니고 판정 없음이다.
- `floors`는 앱마다 본다. `floors`가 없으면 `no_floor`에 이유를 적어야 한다. 둘 다 없으면 얼리지 않는다.
- `act`의 세 줄은 모두 있어야 한다. 누가 무엇을 하는지도 규칙의 줄이다.
- `command`는 `muninn`의 인자다. `{app}`과 `{round}`를 바꿔 넣는다. `run start|resume|rerun`과 `node chat`은 `--budget`이 있어야 한다. `bench scan|rerun`은 `label`을 함께 적고, 그 라벨의 실행을 이 판의 실행으로 센다.
- `pass`가 비어 있으면 그 판은 아무것도 정하지 않는다. 판정은 늘 없음이다. 탐침과 닫기 전 확인도 이렇게 판으로 띄운다.
- `merge_gate`는 없어도 된다. 있으면 그 브랜치의 PR은 판정이 `pass`일 때만 머지된다(4.4).

**명령.** 모두 `uv run python -m devgates.round`다.

| 명령 | 하는 일 |
|---|---|
| `freeze <규칙.md> [--source <파일>]...` | 블록을 검사하고, 읽는 스크립트와 `also`와 `baseline_runs` 파일의 해시를 적고, 글을 Issue에 올린다(4.3의 검사를 거친다). 규칙 글 속의 숫자는 블록, 규칙이 가리키는 파일, `--source`로 댄 파일 가운데 어딘가에 있어야 한다. 답으로 받은 코멘트 id, GitHub의 `created_at`, 글의 해시를 `manifest.json`에 적는다. |
| `start <이름> --checkout <폴더>` | 얼린 것이 없으면 거절한다. Issue의 코멘트가 얼린 뒤에 고쳐졌거나(`updated_at`이 `created_at`과 다르거나 글의 해시가 다르다) 읽는 스크립트가 바뀌었으면 거절한다. 그 checkout의 `muninn spend status --json`이 되지 않거나, API로 도는 Flow인데 그 provider에 상한이 없으면 거절한다. 커밋 안 된 변경이 있는 checkout은 거절하고, 그 checkout의 커밋을 적는다. 문서 밖 diff의 `git patch-id`는 적지 않고, 머지 문이 필요할 때 그 커밋에서 낸다(4.4). 다시 시작할 때 커밋이 다르면 거절한다. 자리마다 `uv run muninn <command>`를 그 checkout에서 띄우고 출력, 시각, 종료 코드, run id를 적는다. 명령은 판이 끝날 때까지 돌므로 `nohup`으로 띄운다. |
| `read <이름>` | 위의 검사를 다시 한다. 읽는 스크립트를 돌려 숫자를 받고, 블록의 줄로 판정을 내 `verdict.json`에 적는다. 한 번 낸 판정은 바뀌지 않는다. 판정이 난 판에는 실행을 더 띄우지 않는다. |
| `post <이름> [--notes <글.md>] [--source <파일>]...` | 판정과 읽은 출력으로 결과 글을 만들어 Issue에 올린다(4.3의 검사를 거친다). 근거는 그 판의 규칙, 읽은 출력, 판정과 `--source`로 댄 파일이다. |

**상한.** 자리를 띄우기 전에 이 판의 실행이 장부에 쓴 합, 돌고 있는 자리들의 `--budget`, 이 자리의 `--budget`을 더한다. `ceiling_usd`를 넘으면 띄우지 않는다. `--budget`이 없는 `bench` 자리는 합이 `ceiling_usd`에 닿았는지만 본다. Codex 로그인으로 도는 Flow는 자리마다 `muninn auth status`를 읽고, 5시간 사용량이 60%를 넘거나 7일 사용량이 70%를 넘으면 띄우지 않는다.

**자리.** 자리 하나는 한 번만 돈다. 프로세스가 끝나면 종료 코드가 무엇이든 끝난 자리다. 실패했거나 `--budget`에 멈춘 실행을 다시 띄우거나 이어 돌리지 않는다. 판을 다시 시작하면 끝나지 않은 자리만 돈다. 돌다가 프로세스가 사라진 자리는 잃은 자리로 적고 다시 띄우지 않는다. 판정을 바꾸려고 실행을 다시 하지 않는다는 규칙을 이렇게 지킨다.

종료 코드가 0이 아닌 자리와 잃은 자리는 빠진 자리다. 빠진 자리가 있으면 판정 없음이다. 규칙의 `runs.may_fail`에 적은 수까지만 빠져도 된다. 읽는 스크립트는 빠지지 않은 자리의 실행을 모두 써야 한다. 적어 둔 것보다 적은 실행으로 통과하지 못하게 하기 위해서다.

**읽는 스크립트.** `uv run python <script> <manifest.json>`으로 돈다. 마지막 줄에 JSON 하나를 찍는다: `{"metrics": {...}, "per_app": {"<app>": {...}}, "runs": ["<run id>", ...]}`. 그 앞에 찍은 글은 읽은 출력으로 남는다.

**판정.** 아래 가운데 하나라도 걸리면 판정 없음이고 이유가 적힌다.
- 규칙 글이나 읽는 스크립트가 얼린 뒤에 바뀌었다.
- 끝나지 않은 자리가 있다. 빠진 자리가 `runs.may_fail`보다 많다. 빠지지 않은 자리의 실행 가운데 스크립트가 쓰지 않은 것이 있다.
- 스크립트가 쓴 실행 가운데 이 판의 실행도 `baseline_runs`의 실행도 아닌 것이 있다.
- 이 판의 실행 가운데 `started_at`이 얼린 시각보다 이르거나 같은 것이 있다.
- 줄이 가리키는 숫자가 없다.

걸리지 않으면: 어느 앱이든 `floors`의 선을 넘어 나빠졌으면 `fail`이다. 선과 같은 값인 앱이 있으면 판정 없음이다. 그다음 `pass`의 줄이 모두 서면 `pass`, `fail`의 줄이 모두 서면 `fail`, 나머지는 판정 없음이다.

**판 밖의 실제 실행은 없다.** 실제 실행을 띄우는 길은 `round start` 하나다. 먼저 돌려 보고 규칙을 나중에 적을 길을 남기지 않기 위해서다. 뒤에 얼린 판은 앞 판의 실행을 자기 실행으로 세지 못한다. 견줄 기준선으로 쓰려면 `baseline_runs`에 적어야 하고, 그 사실이 얼린 글에 남는다.

### 4.3 올리는 글: 숫자는 근거 파일에 있어야 한다 (#315)

`uv run python -m devgates.post --source <파일>... -- <gh 인자>`. 글은 `--body-file`로만 받는다. 검사가 통과하면 `gh <gh 인자>`를 그대로 부른다. 지나가는 `gh` 명령은 글을 올리는 일곱 개뿐이다: `issue create|comment|edit`, `pr create|comment|edit|review`. 머지 같은 다른 명령은 거절한다. `--title`의 글도 같이 본다.

- **재는 숫자로 보는 것:** 소수(`0.221`), 백분율(`57.7%`), 달러(`$8.45`), "N of M"과 `N/M`(`3 of 15`, `51/247`).
- **보지 않는 것:** 버전(`0.167.0`), 날짜와 시각, run id, `#313` 같은 번호, 그냥 정수.
- **통과:** 글의 숫자가 근거 파일 어디엔가 같은 글자로 있다. 부호도 숫자의 일부다. 반올림은 받지 않는다. 근거가 `0.221`이면 글도 `0.221`이다. "N of M"은 근거에 `N/M`으로 있어도 된다. 숫자마다 어느 파일의 몇째 줄에서 찾았는지 찍는다.
- **거절:** 근거에 없는 숫자가 하나라도 있으면 그 숫자들을 찍고 `gh`를 부르지 않는다.

`devgates.round freeze`와 `post`는 규칙 파일과 판의 출력 파일을 근거에 스스로 넣는다.

### 4.4 머지 (#316)

`uv run python -m devgates.merge <PR>`. 아래를 차례로 보고, 모두 지나가면 `gh pr merge <PR> --squash --match-head-commit <본 커밋>`을 부른다. 보는 사이에 머리가 바뀌면 GitHub이 머지를 거절한다. 더 넘길 수 있는 인자는 `--delete-branch`뿐이다.

1. **검사 다섯 개.** PR의 머리 커밋에 대한 기록이 있고, 다섯 명령이 한 번씩 들어 있고, 모두 통과다. 기록은 `uv run python -m devgates.checks`가 그 커밋의 worktree에서 다섯 명령을 돌려 쓴다.
2. **Codex 리뷰.** 아래에 걸리는 diff는 리뷰 기록이 있어야 한다. 기록은 `uv run python -m devgates.review`가 Codex를 돌려 쓰고, 그때의 diff를 `git patch-id`로 적는다.
   - `src/muninn/flows/`, `.claude/hooks/`, `.claude/settings.json`, `devgates/`를 건드린다.
   - 문서(`docs/`, `*.md`, `.claude/rules/`) 밖에서 더하고 뺀 줄이 100줄 이상이다.
   - 리뷰가 하나뿐인데 그 뒤에 문서 밖의 diff가 바뀌었으면 한 번 더 있어야 한다. 둘이 있으면 더 묻지 않는다.
   - 문서는 `docs/`, `.claude/rules/`, `src/` 밖의 `*.md`다. Flow의 프롬프트와 스킬은 `src/` 아래의 Markdown이라 문서가 아니다.
   - 리뷰 기록은 그 PR의 가장 오래된 커밋보다 뒤에 쓰인 것만 센다. 브랜치 이름을 다시 써도 옛 PR의 리뷰가 따라오지 않는다.
   - 리뷰 명령은 Orca의 Codex 홈과 그 아래의 가장 새 Codex를 스스로 찾아 쓴다. PATH의 `codex`는 옛 판일 수 있다.
   - Codex가 사용량 한도 때문에 돌지 못했으면 리뷰 명령이 그 사실을 기록으로 남긴다. 머지는 지나가고 `Codex 리뷰 생략: <이유>`를 찍는다. 다른 이유로 돌지 못했으면(모델 거절, 로그인 실패) 머지는 거절된다. 2026-11-24에 옛 판의 Codex가 모델을 거절한 것을 실행 실패로 보고 건너뛴 적이 있다. 건너뛰기는 Claude가 고르지 못한다.
3. **실패하는 테스트.** 제목이 `fix`로 시작하는 PR에는 `tests/`만 바꾼 커밋이 있어야 하고, 그 커밋에서 바뀐 테스트 파일을 돌리면 실패해야 한다. 명령이 임시 worktree에서 돌려 보고 출력을 남긴다.
4. **판정.** 어느 판의 `merge_gate.branch`가 이 PR의 브랜치면 그 판의 판정이 `pass`여야 하고, 그 판이 잰 커밋의 문서 밖 diff가 PR 머리의 것과 같아야 한다(`git patch-id`). 재고 난 뒤에 코드나 Flow를 고친 PR은 앞의 판정을 물려받지 못한다. diff가 `main`에 이미 있는 번들 Flow의 폴더(`src/muninn/flows/<이름>/`)를 건드리는데 이 브랜치를 가리키는 판이 없으면 거절한다. 새 Flow 폴더를 더하는 것은 묻지 않는다. 사용자가 판정 없이 넣기로 하면 사용자가 GitHub에서 머지한다.

### 4.5 훅 (#317)

`.claude/hooks/gate_raw_commands.py`. `Bash`, `Write`, `Edit`에 건다. 명령을 나누는 일은 정답 훅의 `simple_commands`를 가져다 쓴다. 커밋 메시지나 heredoc 안의 글은 명령으로 보지 않는다. 아래는 이 훅이 따로 푼다.

- `uv run`, `nohup`, `env`, `timeout <시간>` 뒤의 명령. `uv run --directory <폴더>`처럼 값을 받는 옵션은 값까지 건너뛴다.
- `bash -c "..."`, `zsh -c "..."`, `sh -c "..."` 안의 명령.
- `zsh <파일>`이나 `./<파일>`로 돌리는 스크립트 파일의 글. 지금까지 실제 실행은 `.audit/` 아래의 스크립트가 띄웠다.

| 막는 것 | 대신 부를 것 |
|---|---|
| `muninn run start\|resume\|rerun`, `muninn node chat`, `muninn bench scan\|rerun` | `devgates.round start` |
| `muninn spend cap\|uncap` | 없음. 사용자의 명령이다. |
| `gh issue create\|comment`, `gh pr create\|comment\|review`, 글이 든 `gh issue\|pr edit` | `devgates.post` |
| 글이 든 `gh issue\|pr close\|reopen` | 글은 `devgates.post`로 먼저 올리고, 닫기는 글 없이 부른다. |
| `gh pr merge` | `devgates.merge` |
| 쓰는 `gh api`(메서드가 `GET`이 아니거나 필드를 준다). 마일스톤을 만들고 고치는 것은 지나간다. | 없음. 글은 `devgates.post`, 머지는 `devgates.merge`가 `gh`의 명령으로 한다. |
| `.audit/gates/` 아래를 `Write`나 `Edit`로 쓰기 | 없음. `devgates`만 쓴다. |

끄는 환경 변수는 두지 않는다. 훅은 세션이 시작할 때 읽히므로 새 세션부터 듣는다.

### 4.6 기록이 사는 곳

`.audit/gates/`(로컬, 주 작업 폴더)다. worktree에서 불러도 주 작업 폴더의 것을 쓴다. 테스트는 `DEVGATES_HOME`으로 다른 곳을 가리킨다.

- `rounds/<이름>/`: `rule.md`, `manifest.json`, `slots/`, `read.txt`, `verdict.json`
- `checks/<커밋>.json`, `reviews/`: 머지 문이 읽는 기록

## 5. 닫기 전 확인

실수마다 테스트 하나가 그 실수를 재현하고 막히는 것을 본다.

1. 첫 실행 뒤에 Issue의 규칙 글을 고친다. `round read`가 판정을 내지 않는다. 얼리기 전에 시작한 실행을 읽는 스크립트가 세면 판정을 내지 않는다.
2. 상한을 넘겨 띄운다. 진짜 `muninn` 명령과 가짜 API로, 상한에 닿은 실행이 `stopped`로 끝나고 다른 프로세스의 다음 실행도 멈춘다.
3. 근거에 없는 숫자가 든 글을 올린다. 거절되고 `gh`는 불리지 않는다.
4. 판정이 `pass`가 아닌 판이 가리키는 PR, 리뷰 기록 없이 번들 Flow를 바꾸는 PR, 옛 판의 Codex가 모델을 거절해 리뷰가 돌지 못한 PR을 머지한다. 셋 다 거절되고 `gh pr merge`는 불리지 않는다.

훅은 새 세션에서 본다. 이 저장소에서 머리 없는 세션을 하나 띄워 `gh pr merge`가 거절되는지 본다.

## 6. 한계

- 훅은 Bash 명령의 글과 그 명령이 돌리는 스크립트 파일의 글을 본다. 돌 때 만들어지는 명령(변수, 스크립트가 부르는 다른 스크립트)은 보지 못한다.
- 판의 상한은 자리를 띄우기 전에만 본다. `--budget`이 없는 `bench` 자리 하나는 판의 상한을 넘겨 돌 수 있고, 그때는 muninn의 상한만 막는다. `--budget`이 있는 실행도 그때 돌고 있던 호출들의 값만큼 넘을 수 있다.
- 장부는 값을 아는 답만 더한다. 모르는 답은 수로만 남는다.
- 상한이 걸린 provider는 호출마다 그 provider의 줄을 모두 더한다. 장부가 커지면 그만큼 느려진다. Codex의 두 번째 리뷰는 100만 줄에서 검사 한 번에 96ms쯤으로 쟀다. 상한이 없는 provider는 더하지 않는다.
- 장부 파일을 읽을 수 없으면 API로 청구되는 호출은 실패한다. 구독으로 도는 실행은 장부를 열지 않는다.
- Codex가 한도 때문에 못 돌았는지는 출력에 "usage limit"이 있는지로 가린다. Codex 명령이 한도에 걸렸을 때의 출력을 본 적은 없다. 글이 다르면 머지가 거절되고, 그때는 사용자가 GitHub에서 머지한다.
- 기록 파일은 로컬 파일이다. 손으로 쓰면 문이 믿는다. 훅은 `Write`와 `Edit`만 막는다.
- 판은 브랜치 이름에 묶인다. 닫힌 PR의 브랜치 이름을 다시 쓰면 옛 판의 판정을 새 PR에 묻는다. 그때는 다른 브랜치 이름을 쓴다.
- 숫자 검사는 그냥 정수를 보지 않는다. "12 right, 4 wrong" 같은 개수는 지나간다. 슬래시로 쓴 날짜는 비율로, 셸 조각의 위치 인자는 금액으로 읽혀서 그런 글은 고치기 전까지 거절된다.
- `bench scan`은 판의 자리 안에서도 사용량 한도에 멈춘 실행을 스스로 기다렸다 잇는다. 끄려면 muninn을 바꿔야 한다.
- 훅은 500단계쯤 중첩된 명령에서 실패하고, 실패한 훅은 호출을 지나가게 한다. 따옴표 없는 heredoc 안의 `$(...)`는 읽지 않는다.
- 숫자 검사는 근거가 있는지만 본다. 맞는 숫자를 틀리게 설명한 문장, 규칙을 두고 손으로 쓴 판정 문장은 지나간다. 근거 파일이 크면 다른 뜻의 같은 숫자가 맞을 수 있어서, 어디서 찾았는지를 찍는다. Codex의 기록 검토가 본다.
- "동작을 바꾸는 변경"은 Flow 폴더를 건드렸는지로만 안다. 코드만 바꿔 Flow의 동작을 바꾸는 PR은 `merge_gate`를 적지 않으면 지나간다.
- 리뷰 기준 가운데 "설계, 데이터 구조, 공개 인터페이스가 바뀌는 변경"은 코드로 알 수 없어 글로 남는다.
- 장부는 이 일이 머지된 뒤의 지출만 안다. 그 전의 지출은 `spend add`로 한 번 적는다.

## 7. 쪼개기와 순서

1. 이 문서, 결정 0066과 0067, 패키지의 뼈대(`devgates/gh.py`, `devgates/paths.py`).
2. 같이: #313(상한), #314(판), #315(올리기), #316(머지. 판정 검사는 뺀다).
3. #317: 훅, 머지 문의 판정 검사, 5절의 테스트, 규칙 글 줄이기.
4. 상한 넣기는 사용자가 한다. Claude는 그동안 쓴 OpenAI API $16.32를 `spend add`로 적기만 한다. 이틀의 $30이 한 주머니인지는 사용자가 상한의 숫자로 정한다. 상한을 넣기 전에는 API로 도는 실제 실행을 띄울 수 없다. "OpenAI가 모자라면 Anthropic"이라는 순서는 상한 둘로 적을 수 없어 글로 남는다.

이 변경은 Flow의 동작을 바꾸지 않아서 점수로 재는 규칙은 없다. 판정은 5절의 테스트다.
