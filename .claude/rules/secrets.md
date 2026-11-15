# 비밀값 규칙 (muninn)

## 어디에 두나

- **API 키는 `~/.muninn/auth/api.json`에 둔다:** `{"anthropic": "...", "openai": "..."}` 모양이고 권한은 0600이다.
  - `muninn auth login anthropic`, `muninn auth login openai`로 넣는다. 키는 숨김 입력으로만 받고, 명령 인자로는 받지 않는다.
  - 같은 이름의 환경 변수(`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`)가 있으면 파일보다 우선한다. CI에서는 CI의 비밀값 설정으로 이 변수를 넣는다.
  - `.env`는 muninn이 읽지 않는다.
  - 환경 변수 이름은 `env.example`에 값 없이 적는다. 앞에 점이 없어서 `.env*` 읽기 금지와 `.gitignore`에 걸리지 않는다.
- **Codex 로그인 토큰은 `~/.muninn/auth/codex.json`에 둔다.** 권한은 0600이다. muninn이 로그인과 토큰 갱신 때 직접 쓰고 읽는다.
- 다른 설정이 생겨 분리가 필요해지면 `~/.muninn/`에 둔다.

## 새지 않게 막는 것

1. `.gitignore`가 `.env`와 `.env.*`를 뺀다.
2. 커밋 직전에 gitleaks가 스테이지된 변경을 검사한다(`.githooks/pre-commit`). 비밀값이 보이면 커밋이 막힌다.
   - 저장소를 새로 받으면 한 번 실행한다: `git config core.hooksPath .githooks`
   - gitleaks가 없으면 커밋이 막힌다. `brew install gitleaks`로 설치한다.
3. 에이전트는 `.env`와 `~/.muninn/auth/`를 읽지 않는다. `.claude/settings.json`의 `permissions.deny`로 막는다. 읽으면 키가 대화 기록이나 LLM 요청에 실릴 수 있기 때문이다.

## 하지 말 것

- 비밀값을 코드, 테스트, 실행 기록, 로그, Issue, PR에 쓰지 않는다.
- 실행 기록과 로그에 요청 헤더나 환경 변수를 통째로 남기지 않는다.
- 키를 명령 인자로 받지 않는다. `muninn auth status`를 포함해 어떤 출력에도 키나 키의 일부를 찍지 않는다.
- gitleaks 검사를 `--no-verify`로 건너뛰지 않는다.
