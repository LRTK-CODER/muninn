# `audit` Flow의 현재 상태 절, 2026-11-27 오전까지

`CLAUDE.md`의 "현재 상태"에 2026-11-27 오전까지 있던 `audit` 절이다. 그날 번들 Flow가 바뀌면서 절을 다시 썼고, 여기에 그대로 옮겼다. 숫자의 원래 글은 #199에 있다.

### 진행 중: `audit` Flow (마일스톤 "Audit flow", #199, #282)

- `muninn run start <프로젝트> --flow audit`. 메인 에이전트가 실린 Cloudflare security-audit 스킬(커밋 `c1c8a8c`)을 읽고 `spawn_subagent`로 읽기 전용 서브에이전트를 띄운다(결정 0051, 0052). 대상 코드를 실행하지 않아서 기록은 `needs_validation`까지만 나온다.
- muninn이 쥔 것: 대화와 비용 기록, `--budget`, 동시에 도는 서브에이전트 수, 끝난 결과의 검사, 장부의 담당 ID 검사, 열린 일 돌려보내기와 마지막 비평(`critic_rounds`, 결정 0054, 0058, 0059), 요약(결정 0057), 일시적인 모델 오류의 재시도(#276), 깨진 JSON 답을 그 서브에이전트에게 돌려보내기(#278).
- Flow 옵션 `bookkeeping: muninn`(결정 0060, #283, #284)을 주면 장부와 기록 파일을 muninn이 쥔다. 에이전트는 `add_units`, `apply_reply` 같은 도구로만 바꾸고, `units`와 함께 띄운 사냥꾼의 답은 muninn이 장부에 옮긴다. 번들 `audit` Flow에는 넣지 않았다.
- 2026-11-26~27의 실제 실행이다. 모두 `openai:gpt-6-luna`이고 한 번씩이다. "맞은 단서"는 2026-11-24에 Sonnet 5.5로 돌린 스킬 실행의 단서(VAmPI 11개, Shynet 5개) 가운데 눈을 가린 판정자가 기록과 짝지은 수다.

| 앱, 프로필 | 코드 | 시간 | 비용 | 메인 모델 호출 | 기록 | 맞은 단서 |
|---|---|---|---|---|---|---|
| VAmPI `standard` | `1e5e2c7` | 99분 | $1.12 | 613 | 13 | 8/11 |
| VAmPI `standard` | `8cd0246` | 77분 | $0.86 | 505 | 14 | 9/11 |
| VAmPI `quick` | `8cd0246` | 51분 | $0.53 | 380 | 10 | 6/11 |
| VAmPI `standard`, `bookkeeping: muninn` | `125097b` | 55분 | $0.71 | 254 | 18 | 8/11 |
| VAmPI `standard`, `bookkeeping: muninn` | `8852b46` | 65분 | $0.88 | 230 | 25 | 9/11 |
| Shynet `quick` | `8cd0246` | 37분 | $0.42 | 276 | 4 | 1/5 |
| Shynet `standard`, `bookkeeping: muninn` | `8852b46` | 137분 | $1.79 | 626 | 21 | 3/5 |

- 미리 적은 규칙으로 읽으면 `standard` 두 실행은 "관문이 통한다"다. `quick`도 선을 넘었지만 시간이 `standard`의 67%라서 프로필은 `standard`로 뒀다. `bookkeeping: muninn`은 두 번 모두 "판정 없음"이라 번들 Flow에 넣지 않았다. 그 규칙의 한 줄(기록의 절반 이상이 단서와 맞는다)은 기록이 22개를 넘으면 넘을 수 없다. 규칙과 결과 글은 #199에 있다.
- Shynet은 `standard`와 `bookkeeping: muninn`으로 137분이 걸렸다. 사용자는 2026-11-26에 한 시간은 너무 길다고 했다.
- 지금은 시간의 대부분이 서브에이전트를 기다리는 데 든다(`bookkeeping: muninn`의 둘째 VAmPI 실행에서 69%).
- 한계: 한 번씩이다. 기준이 정답이 아니라 다른 모델의 실행이다. VAmPI는 유명한 연습용 앱이다. `quick`에서는 muninn의 비평 관문이 프로필이 미룬 단위를 다시 시킨다. 재시도가 모두 실패하면 감사가 처음부터 다시 돈다. 감사 기록을 채점하는 방법은 정해지지 않았다.
