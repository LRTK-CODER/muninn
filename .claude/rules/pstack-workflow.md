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

0. 새 기능이나 설계가 필요한 작업은 `brainstorming` 스킬(`.claude/skills/brainstorming/`)로 설계 문서까지만 만든다. 설계 문서가 승인되면 1번으로 간다.
   - 이 스킬은 Superpowers 7.0.2의 brainstorming을 복사해 끝부분만 pstack으로 넘기게 고친 것이다. Superpowers 플러그인은 이 프로젝트에서 꺼 두었다(`.claude/settings.json`).
1. 간단하지 않은 작업(기능, 버그 수정, 리팩터링, 조사)은 `/pstack:poteto-mode`로 시작한다.
   - 오타, 한두 줄 수정, 단순 설정 변경은 pstack 없이 바로 처리한다.
2. 메인 세션(Opus)이 계획과 설계를 하고, Sonnet subagent가 구현한다.
3. Claude가 직접 검증한다(테스트 실행, 앱 실행).
4. 아래 "Codex 교차 리뷰" 기준에 해당하면 Codex 리뷰를 1회 돌린다.
5. 커밋하거나 PR을 연다.

## 사용량 규칙 (Claude Max 5x)

- `arena`, `swarm`, `architect`, `interrogate`처럼 subagent를 여러 개 띄우는 스킬은 사용자가 직접 요청할 때만 쓴다.
  - playbook 단계가 이런 스킬을 부르면 건너뛰고 한 줄로 알린다: `생략: <스킬>. 사용자 요청 시에만 실행.`
- 이런 스킬을 실행할 때도 Claude subagent는 최대 2개까지만 띄운다.
- 사용량 한도에 걸리면 구현 역할부터 effort를 `medium`으로 낮춘다. 판단 역할은 그대로 둔다.

## Codex 교차 리뷰

- **언제:** 아래 둘 중 하나일 때 작업 하나(또는 PR 하나)당 1회.
  - 커밋 전 변경이 100줄 이상
  - 설계, 데이터 구조, 공개 인터페이스가 바뀌는 변경
- **하지 않을 때:** 작은 변경, 문서만 바꾼 변경, 설정만 바꾼 변경.
- **명령:** 항상 읽기 전용으로 실행한다. Codex는 파일을 고치지 않는다.
  - 커밋 전: `codex exec -s read-only review --uncommitted`
  - 브랜치나 PR: `codex exec -s read-only review --base main`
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
