# muninn CLI 설계

- 날짜: 2026-11-14
- 상태: **초안.** 라이브러리 선택은 직접 설치해서 확인한 뒤 결정 파일로 확정한다.
- 전체 설계 초안: `2026-11-14-muninn-design.md`

## 목적

muninn을 터미널과 CI에서 쓰기 위한 CLI의 명령, 화면, 저장 위치를 정한다.

## 정한 것 **[결정]**

### 기능

- **웹에서 지원하는 기능은 CLI에서도 똑같이 지원한다.** 기능은 `core`에 한 번만 만들고, 웹 API(`api/`)와 CLI(`cli/`)는 그것을 부르기만 한다.

### 명령

대상 다음에 동작을 쓴다(`gh pr create`처럼). 대상만 치면 쓸 수 있는 동작 목록을 보여준다.

```
muninn project create <이름> --source <경로|git 주소>
muninn project list | show <이름> | delete <이름>

muninn run start <프로젝트> [--flow] [--budget]
muninn run resume <run>
muninn run rerun <run> --from <node>
muninn run list [<프로젝트>] | show <run> | view <run>
muninn run export <run> --format sarif|json

muninn node show <run> <node>        노드 결과 JSON과 에이전트 대화
muninn node chat <run> <node>        노드에 질문하거나 정보 주기

muninn bench run [--set dev|holdout]
muninn bench report

muninn auth login codex | logout | status
```

### 화면

- **터미널:** 노드별 진행 표시를 보여준다(완료, 실행 중, 대기, 걸린 시간, 도구 호출 수). 끝나면 결과 요약과 웹에서 자세히 보는 명령(`muninn run view <run>`)을 알려준다.
- **CI:** 진행 표시 없이 결과를 한 줄씩 출력한다.

```
✔ 기술 스택 분석      2.1s
⠋ 소스코드 분석       1m 12s  (도구 호출 14회)
○ 취약점 진단
○ 보고서
```

### 저장 위치

```
~/.muninn/                (MUNINN_HOME 환경 변수로 바꿀 수 있다)
├── muninn.db             SQLite: 프로젝트, 실행, 노드 상태, 비용, LangGraph 체크포인트
├── auth/codex.json
└── projects/<이름>/
    ├── source/           분석할 소스 코드 (커밋이나 내용 해시로 고정)
    └── runs/<run>/       노드 결과 JSON, 에이전트 대화, 로그
```

- DB는 하나로 모은다. 모든 프로젝트의 실행 목록과 벤치마크 추이를 한 번에 조회하기 위해서다.
- 노드 결과와 대화처럼 큰 내용은 파일로 둔다.
- 여러 사람이 쓰는 서버가 필요해지면 PostgreSQL로 바꾼다.

## 방식 (Approaches)

| 선택지 | 특징 |
|---|---|
| **Typer + Rich (선택)** | 함수의 타입 힌트로 명령을 만들어 mypy `--strict`와 맞는다. 묶인 명령을 만들기 쉽다. Rich로 진행 표시와 표를 그린다. |
| Click + Rich | 더 세밀하지만 코드가 길다. OML이 썼다. |
| Cyclopts + Rich | Typer와 비슷하고 더 새롭다. 자료가 적다. |

- 터미널 안의 전체 화면 UI가 필요하면(`node chat`, 터미널 Flow 화면) **Textual**을 더한다. Rich 위에서 돌아가서 나중에 추가해도 다시 만들 부분이 거의 없다. Bubble Tea는 Go용이라 쓰지 않는다.

## 빌더 몫

- 각 명령의 옵션 세부, 출력 문구, 종료 코드
- 진행 표시와 결과 표의 세부 모양
- `node chat`의 터미널 화면을 Rich로 만들지 Textual로 만들지
