# Git 작업 규칙 (muninn)

## 목적

muninn의 브랜치, 커밋, PR, Issue, 주석, 라벨 규칙을 정한다. pstack의 `opening-a-pr` 규칙을 기본으로 하고, pstack에 없는 것만 여기서 더한다.

## 언어

- 커밋, PR, Issue, 코드 주석은 **영어**로 쓴다.
- 사용자와의 대화와 `.claude/rules/` 같은 내부 문서는 한국어로 쓴다.

## 브랜치

- main에서 바로 딴 작은 브랜치로 작업한다. 큰 작업은 PR 스택으로 나눈다(pstack 규칙).
- 이름은 `type/short-description` 형식이다. 예: `feat/flow-runner`, `fix/codex-login`.
- `type`은 PR 제목의 type과 같은 단어를 쓴다: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `perf`.

## main 보호

GitHub 무료 계정의 비공개 저장소라 GitHub 브랜치 보호를 쓸 수 없다. 로컬 훅(`.githooks/`)으로 대신 막는다.
- `pre-commit`: main에 커밋하면 막는다. 단, 저장소의 첫 커밋은 허용한다.
- `pre-push`: 원격 main에 push하면 막는다. 단, 원격에 main이 아직 없을 때(첫 push)는 허용한다.
- main에는 GitHub에서 PR을 squash 머지해서만 들어간다.
- 훅을 켜려면 저장소마다 한 번 실행한다: `git config core.hooksPath .githooks`
- 훅을 `--no-verify`로 건너뛰지 않는다.

## 커밋

- 작게, 순서대로 나눈다. 커밋 하나가 PR 하나가 될 수 있어야 한다(pstack 규칙).
- 제목은 Conventional Commits 형식이다: `type(scope): subject`. 끝에 마침표를 찍지 않는다.
- 본문은 제목을 반복하지 않는다.

## PR

- 제목은 커밋과 같은 `type(scope): subject` 형식이다.
- 본문은 pstack 형식을 따른다: `## Why`, `## What changed`, `## Scope`, `## Tradeoffs`, `## Blast Radius`, `## Verification`. 40줄 이내로 쓴다.
- Issue를 해결하는 PR은 본문에 `Closes #<번호>`를 넣는다.
- draft로 열지 않는다.
- **squash 머지**한다. PR 본문이 그대로 main의 커밋 메시지가 된다.
- PR은 `uv run python -m devgates.post -- pr create ... --body-file <파일>`로 열고 `uv run python -m devgates.merge <PR>`로 머지한다. `gh pr create`와 `gh pr merge`를 직접 부르면 훅이 막는다(결정 0067, `pstack-workflow.md` "문").

## Issue

- 다음 세 가지만 Issue로 만든다.
  - 버그
  - 조사가 필요한 일
  - PR 여러 개로 나뉘는 큰 작업
- 작은 수정은 Issue 없이 PR만 연다.
- Issue와 코멘트는 `uv run python -m devgates.post -- issue create|comment ... --body-file <파일>`로 올린다. 글에 숫자가 있으면 `--source`로 근거 파일을 댄다.

## 로드맵

- 나중에 만들 기능은 Issue 하나로 미리 등록하고 `roadmap` 라벨을 붙인다. 목표만 적는다. 범위와 완료 조건은 그 기능을 설계할 때 채운다.
- 만들기 시작한 기능은 GitHub 마일스톤 하나로 만들고, 그 기능의 작업 Issue를 거기에 넣는다. 진행은 저장소의 Milestones 페이지에서 본다. 하위 Issue는 쓰지 않는다.
  - 마일스톤 만들기: `gh api repos/{owner}/{repo}/milestones -f title="<이름>"`
  - Issue를 넣기: `gh issue edit <번호> --milestone "<이름>"`
- 기능을 만드는 데 필요한 조사 Issue는 그 기능의 마일스톤에 넣는다.
- 새 기능을 만들지 정하는 조사는 사용자가 시킬 때 독립 `research` Issue로 만든다. 만들기로 결론이 나면 `roadmap` Issue를 등록한다.
- 버그는 찾는 대로 `bug` Issue로 만들고 별도 PR로 고친다. 진행 중인 기능을 막는 것만 먼저 고친다.

## 라벨

종류 라벨 하나와 영역 라벨 하나 이상을 붙인다.

| 종류 | 뜻 |
|---|---|
| `bug` | 잘못 동작함 |
| `feature` | 새 기능 |
| `research` | 조사, 결정 근거 찾기 |
| `docs` | 문서 |
| `chore` | 설정, 의존성, 정리 |

| 영역 | 뜻 |
|---|---|
| `area:core` | 도메인 모델(Flow, Node, Run, Finding), Flow 실행기, LangGraph 그래프, 실행 기록 |
| `area:agent` | LLM 에이전트 노드, LLM 어댑터(Claude, OpenAI, Codex 로그인) |
| `area:tool-node` | 도구 노드, 도구 정의 파일, Docker 실행 |
| `area:web` | 웹 화면 |
| `area:cli` | CLI |
| `area:ci` | CI 연동, SARIF |
| `area:benchmark` | 벤치마크 데이터, 점수 계산 |
| `area:project` | 프로젝트 전체에 걸친 규칙, 결정, 설정, 도구 |

`roadmap` 라벨은 나중에 만들 기능의 Issue에 종류 라벨과 함께 붙인다.

## 주석

- 기본적으로 주석을 쓰지 않는다. PR 전에 `/pstack:no-comments`로 정리한다.
- 우리가 바꿀 수 없는 제약(외부 API의 동작 등)을 설명하는 주석만 남긴다. 영어로 쓴다.
