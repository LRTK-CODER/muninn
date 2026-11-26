# pstack 작업 규칙 (muninn)

## 목적

muninn에서 pstack을 쓸 때 모델을 어떻게 나누고, 한정된 사용량(Claude Max 5x, ChatGPT Plus) 안에서 어떻게 검증할지 정한다.

## 적용 범위

- muninn 저장소에서 하는 모든 Claude Code 세션.
- 다른 프로젝트에는 적용하지 않는다.

## 모델 설정

pstack은 아래 역할 줄을 읽어 subagent의 모델과 effort를 정한다. 한 줄에 역할 하나이고, 형식은 `역할: 모델 effort`다. 한 줄을 지우면 그 역할은 pstack 기본값으로 돌아간다. 값이 `inherit-parent`나 `auto`면 그 역할은 부모 세션 모델로 실행된다.

```
# budget: medium (high)
feature, refactoring: sonnet high
bug-fix: sonnet high
perf-issue: sonnet high
hillclimb: sonnet high
judgment and prose: opus high
hardest tasks: opus xhigh
how explorer: sonnet high
how explainer: opus high
why investigators: sonnet high
why synthesizer: opus high
reflect tooling: sonnet high
reflect judgment, divergent, synthesizer: opus high
arena runners: opus high, sonnet high
arena cross-judge pool: sonnet high, opus high
swarm workers: sonnet high
architect runners: opus high, sonnet high
interrogate reviewers: opus high, sonnet high
```

- Claude가 아닌 모델의 교차 리뷰는 위 역할 줄로 지정할 수 없다. 아래 "Codex 교차 리뷰"를 따른다.
- 모델을 바꿀 때는 위 역할 줄을 직접 고친다.
- `/pstack:setup-pstack`은 결과를 `~/.claude/rules/pstack-models.md`(전역)에 쓴다. 실행했다면 그 파일의 역할 줄을 위 블록에 옮기고 전역 파일은 지운다. 두 곳에 역할 줄이 있으면 값이 충돌할 수 있다.

## 절차

무엇을 만들지는 `docs/superpowers/specs/2026-11-17-development-process-design.md` 2절과 `roadmap` 라벨 Issue가 정한다(결정 0024). 거기에 없는 기능이 필요하면 Claude는 Issue를 만들고 결정 파일에 이유를 적은 뒤 만든다(아래 "자동 진행").

기능 하나는 아래 순서로 만든다.

0. **설계.** `brainstorming` 스킬(`.claude/skills/brainstorming/`)로 최소 버전의 설계 문서를 쓴다. 자동 진행에서는 Claude가 정하고, 사용자가 묻고 하라고 한 일에서는 사용자가 승인한다. 정해진 결정은 구현 전에 결정 파일로 남긴다(`decisions.md`).
   - 이 스킬은 Superpowers 7.0.2의 brainstorming을 복사해 끝부분만 pstack으로 넘기게 고친 것이다. Superpowers 플러그인은 이 프로젝트에서 꺼 두었다(`.claude/settings.json`).
1. **쪼개기.** Claude가 Issue로 나누고 그 기능의 GitHub 마일스톤에 넣는다(`git-workflow.md`). Issue마다 `Done when`에 돌려서 확인할 수 있는 조건을 적는다.
2. **시작.** Claude가 `start-pstack` 스킬(`.claude/skills/start-pstack/`)로 poteto-mode를 직접 연다(사용자, 2026-11-26). 세션마다 한 번이면 되고, 그 세션에서 다음 일로 넘어갈 때는 다시 열지 않는다. 사용자가 `/pstack:poteto-mode`를 입력한 세션에서는 부르지 않는다.
   - pstack 스킬 대부분은 Claude가 `Skill` 도구로 부르지 못하게 표시돼 있다(`disable-model-invocation`). Claude Code 문서에는 플러그인 스킬의 이 표시를 바꾸는 설정이 없다(2026-11-26에 확인). 그래서 pstack의 Claude Code 안내(`docs/harness/claude-code.md`)가 정한 대로 `SKILL.md`를 읽어서 따른다. poteto-mode가 가리키는 다른 pstack 스킬도 같은 방법으로 연다.
   - 프로세스 설계는 이 단계를 사용자가 입력한다고 적었다. 사용자가 2026-11-26에 Claude에게 위임하겠다며 pstack을 Claude가 쓸 수 있게 하자고 했다. 여는 방법과 이 문장은 Claude가 정했고, 사용자가 읽고 승인한 것은 아니다.
3. **만들기.** 메인 세션(Opus)이 계획과 설계를 하고, Sonnet subagent가 구현한다. Issue 하나에 브랜치와 worktree 하나, PR 하나다.
4. **검증.** Claude가 직접 검증한다(테스트 실행, 앱 실행). 아래 "Codex 교차 리뷰" 기준에 해당하면 Codex 리뷰를 1회 돌린다.
5. **머지.** PR을 열고 squash 머지한다.
6. **닫기 전 확인.** 기능의 Issue가 모두 닫히면 실제 앱으로 처음부터 끝까지 한 번 돌려 설계의 완성 조건을 확인한다.
7. **끝.** 인수인계서를 쓰고 `CLAUDE.md` 현재 상태를 고친다. 다음 일을 "자동 진행"의 순서로 골라 바로 시작한다.

기능이 아닌 일도 같은 기준을 따른다.

- 간단하지 않은 버그 수정, 조사, 리팩터링은 `start-pstack`으로 poteto-mode를 열고 시작한다.
- 오타, 한두 줄 수정, 단순 설정 변경은 pstack 없이 바로 처리한다.

## 누가 정하나

- **사용자:** 다음에 만들 기능, 설계 승인, 제품 판단(예: 보고서에 무엇을 담을지).
- **Claude:** Issue 쪼개기, 구현 방식, 리뷰 지적 처리, 머지.
- Claude가 위임받아 정한 것은 결과만 보고한다. 사용자에게 확인을 다시 넘기지 않는다.
- 자동 진행에서는 다음 일과 설계를 Claude가 정하고 결과를 보고한다. Claude가 정하지 않는 것은 아래 "자동 진행"에 적혀 있다.

## 자동 진행

사용자는 묻지 않고 계속 진행하기를 원한다(2026-11-15, 2026-11-17, 2026-11-19, 2026-11-26). 그래서 이 프로젝트의 기본은 자동 진행이다. 사용자가 "물어보고 해"라고 하면 그 일에서는 묻는다.

- **다음 일은 Claude가 고른다.** 순서는 아래와 같다.
  1. 열린 PR과 진행 중인 마일스톤의 Issue
  2. 가장 최근 인수인계서의 "다음에 할 일"
  3. `CLAUDE.md` "현재 상태"에 다음 일로 적힌 것
  4. `roadmap` 라벨 Issue. Claude가 고르고 이유를 결정 파일에 적는다.
- **설계는 Claude가 정한다.** 설계 문서와 결정 파일을 쓰고, `Decided by`에 Claude가 정했고 사용자가 읽지 않았다고 적는다. `brainstorming` 스킬의 질문과 승인 단계는 건너뛴다.
- **보고를 질문으로 끝내지 않는다.** 고른 것, 이유, 사용자가 바꾸려면 할 말을 한 줄씩 적고 다음 일을 시작한다.
- **일 하나가 끝나면 바로 다음 일로 간다.** 고를 일이 없으면 인수인계서를 쓰고 멈춘다.
- **기본 Flow의 동작을 바꾸는 변경은 미리 적은 규칙을 통과했을 때만 넣는다.** 보고의 첫 줄에 무엇이 달라지는지(점수, 비용, 구독 사용량) 적는다.

Claude가 정하지 않는 것이 있다. 아래 일은 채택도 기각도 하지 않는다. 열어 둔 채 보고의 첫머리에 적고, 그 일에 걸리지 않는 다른 일을 계속한다.

- 사용자가 정한 결정 파일이나 승인한 설계가 "사용자에게 묻는다"고 한 것. 예: 정밀도가 62% 아래인 변경을 남길지(통제 표 설계 5절 7번)
- 사용자가 선호를 말했거나, 고르지 않겠다고 한 선택
- 사용자의 결정을 기다리는 Issue 닫기
- 사용자가 정한 결정 파일 바꾸기
- Claude의 권한을 넓히는 규칙 수정과 메모리 수정
- 돈이 드는 실행. 사용자가 정한 지출 상한 안에서만 돌린다. 상한이 없거나 모자라면 돌리지 않고, 필요한 금액을 보고한다.
- holdout 실행(프로세스 설계 5절)
- 되돌릴 수 없는 일: 머지되지 않은 브랜치나 실행 기록 지우기, 공유 브랜치에 강제 push
- 비밀값이 필요한 일, 저장소 밖 사람에게 보이는 글

이 문서의 다른 절이 정한 멈춤(Claude 사용량 한도, Codex 사용량 기준)은 그대로다.

이 절은 결정 0024와 다르다. 0024는 사용자가 다음 기능을 고르고 설계를 승인한다고 정했다. 사용자가 2026-11-19에 계속 자동 개발을 요청해서 Claude가 이 절을 썼고, 사용자가 문장을 읽고 승인한 것은 아니다. 사용자가 승인하면 0024를 대신하는 결정 파일을 쓴다. 되돌리라고 하면 이 절을 지운다.

사용자는 2026-11-26에 Claude에게 위임해서 알아서 수행하게 하고 싶다고 했다. 위의 "Claude가 정하지 않는 것"을 바꾸라는 말은 없었고, 그 목록은 그대로다.

## pstack에서 쓰는 것

- **쓴다:** `/pstack:poteto-mode`의 Feature, Bug fix, Investigation, Hillclimb, Autonomous run 절차와 `poteto-agent` subagent, `/pstack:ketchup`(현황), `/pstack:show-me-your-work`(지난 작업의 감사).
- **쓰지 않는다:** Orchestrate, Autopilot. 클라우드 에이전트 여러 개를 전제로 하는데, 이 프로젝트는 Claude subagent를 4개까지만 띄운다.

## 자리를 비울 때

- 세션을 열어 둔다. 세션이 닫히면 멈춘다.
- Claude는 차례를 넘기기 전에 다음에 할 일을 결정 기록(`.audit/`)에 한 줄로 적는다.
- Claude를 깨우는 신호로는 작업이 끝날 때 오는 알림(subagent, 백그라운드 명령)을 쓴다. 시간 예약은 2026-11-17에 4번 중 2번만 울려서 쓰지 않는다.
- 맡은 일이 남아 있는 동안에는 기한이 있는 대기 명령을 백그라운드에 항상 하나 걸어 둔다. 이 명령은 일이 끝났는지 확인하다가 기한이 지나면 스스로 끝난다. 그래서 일이 멈춰 버려도 기한에 깨어난다.
- 깨어났을 때 성공이면 다음 일을 한다. 실패나 기한 초과면 원인에 맞게 두 번까지 다시 시도한다. 그래도 안 되면 인수인계서를 쓰고 멈춘다. 사용량 한도면 초기화 시각까지 기다리는 대기 명령을 건다.
- 작업 하나가 끝날 때마다 결정 기록에 한 줄을 남긴다.

## 점수 실험

규칙은 프로세스 설계 문서 5절에 있다. 요점만 적는다.

- 1단계 동안에는 새 실험을 시작하지 않는다.
- 변경을 고를 때는 dev 점수만 본다. holdout은 큰 단계가 끝날 때 고정한 후보에만 돌린다.
- 기능 작업이 먼저다. Codex 5시간 사용량 60%나 7일 사용량 70%를 넘으면 실험을 멈춘다.
- 측정 실행의 모델은 `gpt-6-luna`다(사용자, 2026-11-19). 실험용 Flow 파일에 `openai:gpt-6-luna`를 적는다. 견줄 기준선은 라벨 `api6-base`와 `api6-controls`다(앱 9개를 3번씩). `api56-base`와 바로 견주지 않는다.
  - 경로는 #108 때 사용자가 정한 OpenAI API를 그대로 쓴다. 이 문장은 Claude의 해석이다.
  - 기본 Flow의 모델도 `codex:gpt-6-luna`다(사용자, 2026-11-20, 결정 0036).

## 사용량 규칙 (Claude Max 5x)

- `arena`, `swarm`, `architect`, `interrogate`처럼 subagent를 여러 개 띄우는 스킬은 사용자가 직접 요청할 때만 쓴다.
  - playbook 단계가 이런 스킬을 부르면 건너뛰고 한 줄로 알린다: `생략: <스킬>. 사용자 요청 시에만 실행.`
- 이런 스킬을 실행할 때도 Claude subagent는 최대 4개까지만 띄운다(사용자, 2026-11-20. 이전에는 2개였다).
- 기능을 병렬로 만들 때도 같은 한도를 쓴다. 사용자가 2026-11-20에 다른 기능도 병렬로 개발할 수 있지 않냐고 물었고, 그 뒤에 한도를 올렸다. "기능 병렬 개발에도 쓴다"는 Claude의 해석이다.
- 사용량 한도에 걸리면 구현 역할부터 effort를 `medium`으로 낮춘다. 판단 역할은 그대로 둔다.

## Codex 교차 리뷰

- **언제:** 아래 둘 중 하나일 때 작업 하나(또는 PR 하나)당 1회.
  - 커밋 전 변경이 100줄 이상
  - 설계, 데이터 구조, 공개 인터페이스가 바뀌는 변경
- **하지 않을 때:** 작은 변경, 문서만 바꾼 변경, 설정만 바꾼 변경.
- **모델:** `gpt-6.2-sol`로 돌린다(사용자, 2026-11-18). 명령에 `-m gpt-6.2-sol`을 붙인다.
- **명령:** 항상 읽기 전용으로 실행한다. Codex는 파일을 고치지 않는다.
  - 커밋 전: `codex exec -m gpt-6.2-sol -s read-only review --uncommitted`
  - 브랜치나 PR: `codex exec -m gpt-6.2-sol -s read-only review --base main`
- **로그인 위치:** 사용자는 Orca 터미널에서 Codex에 로그인한다. Orca는 로그인을 `~/Library/Application Support/orca/codex-accounts/<계정>/home/`에 두고, 자기 터미널에만 `CODEX_HOME`을 설정한다. Claude Code 셸에는 이 변수가 없어서 Codex가 오래된 `~/.codex/`를 읽고 401로 실패한다. 그래서 위 명령 앞에 `CODEX_HOME`을 붙인다.
  - `CODEX_HOME="$(dirname "$(ls -t ~/Library/Application\ Support/orca/codex-accounts/*/home/auth.json | head -1)")" codex exec ...`
  - `codex login status`는 파일이 있는지만 본다. 토큰이 유효한지는 알려 주지 않는다.
- **결과 처리:** 문제마다 테스트나 실행으로 재현되는지 확인하고, 재현된 것만 고친다. 재현되지 않은 문제는 버린 이유를 한 줄씩 사용자에게 알린다.
- **한도 초과나 실행 실패:** 리뷰를 건너뛰고 `Codex 리뷰 생략: <이유>`라고 한 줄 남긴다. 작업은 멈추지 않는다.

## 완료 전 체크리스트

- [ ] Claude가 테스트나 실행으로 직접 검증했다.
- [ ] Codex 리뷰 기준에 해당하면 리뷰를 돌렸거나, 생략 이유를 남겼다.
- [ ] Codex 지적 중 재현된 것만 고쳤고, 버린 것은 이유를 알렸다.
- [ ] 건너뛴 pstack 스킬이 있으면 `생략:` 줄로 알렸다.

## 관련 파일

- `.claude/settings.json`: pstack 플러그인 활성화 (이 프로젝트만)
