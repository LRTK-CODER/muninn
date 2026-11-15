# Anthropic, OpenAI API 공급자 설계

- 날짜: 2026-11-15
- 크기: 작은 변경 (짧은 설계)

## 왜

지금은 Codex 구독 로그인으로만 스캔할 수 있다. 사용자에 따라 구독 대신 API 키로 쓰고 싶을 수 있다.

## 목표

- Flow의 `model`에 `anthropic:<모델>`이나 `openai:<모델>`을 적으면 API 키로 실행된다(결정 0007의 모델 이름 형식).
- 비용은 `Billing.API`로 표시된다.

## 하지 않는 것

- 실행 중 공급자 바꾸기, API 사용량 한도 표시, 기본 모델 변경(Luna 그대로).
- 그 밖의 공급자(Gemini 등). 같은 방식으로 나중에 더할 수 있다.

## 방법

| 방법 | 결과 |
|---|---|
| LangChain `init_chat_model` + 공식 공급자 패키지(`langchain-anthropic`, `langchain-openai`) | 선택 |
| LiteLLM(`langchain-litellm` 포함) | 2026-03-24 PyPI 공급망 사고(악성 1.82.7, 1.82.8). LiteLLM 패키지가 설치되는 방식은 쓰지 않는다 |
| any-llm, aisuite | 에이전트 루프를 다시 짜야 하고, Codex는 LangChain에 남아 루프가 두 벌이 된다 |

사용자가 첫 번째를 골랐다. 지금의 에이전트 루프, 도구 호출, 비용 계산, 사용량 표시를 그대로 쓴다. 각 공식 패키지는 회사의 공식 SDK를 감싼다.

## 정한 것

- 공급자 이름(`codex`, `anthropic`, `openai`)에서 어댑터로 가는 표를 하나 둔다. `if` 분기를 늘리지 않는다.
- API 공급자는 `init_chat_model` 또는 공식 패키지의 모델 클래스로 만든다. `max_retries`는 Codex와 같은 정책을 따른다.
- API 키는 `~/.muninn/auth/api.json`(권한 0600, `{"anthropic": "...", "openai": "..."}`)에 둔다. Codex 로그인과 같은 폴더다(`.claude/rules/secrets.md`).
- `muninn auth login anthropic|openai`는 키를 숨김 입력으로 받아 저장한다. 명령 인자로는 받지 않는다. `logout`은 그 공급자의 키만 지운다. `status`는 키가 어디서 오는지(환경 변수인지 파일인지)만 보이고 키는 찍지 않는다.
- 환경 변수 `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`가 있으면 파일보다 우선한다(CI용). `.env`는 읽지 않는다.
- 키가 없으면 실행 전에 환경 변수 이름과 `muninn auth login <공급자>`를 알려 주고 멈춘다. `api.json`이 깨졌으면 파일 이름만 알려 준다. 키 값은 로그, 실행 기록, 오류 메시지에 남기지 않는다.
- 단가 확인(결정 0013), 비용 계산, strict 출력은 지금 구조를 그대로 탄다.
- 새 의존성은 `uv.lock`에 버전과 해시로 고정한다.
- 공급자 라이브러리 선택은 결정 파일로 남긴다.

## 구현할 때 확인할 것

- Anthropic 모델에서 strict 출력(`with_structured_output(..., strict=True)`)이 되는지. 안 되면 그 공급자에서만 strict를 끄고 지금처럼 Pydantic 검증으로 거르는 방법을 쓴다.
- 두 공급자 모두 토큰 사용량(`usage_metadata`)과 캐시 토큰이 나오는지. 비용 계산이 이 값에 기대고 있다.
- 실제 API 호출 확인은 사용자가 `muninn auth login`으로 키를 넣은 뒤에 한다. 비용이 들므로 짧은 호출로만 확인한다.

## 구현자에게 맡기는 것

- 어댑터 모듈의 이름과 위치, 테스트 구성. 테스트는 실제 API를 부르지 않는다.
