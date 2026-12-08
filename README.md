# K-Company Graph

**사업자등록번호 하나로 한국 기업의 공식 정보 4종을 합치고, 바뀌면 서명된 웹훅으로 알려주는 API.**

공공 API만 사용합니다. 크롤링 없음, 우회 없음, 개인정보 없음(법인·사업자 정보만).

## 라이브

- 서비스: https://k-company-graph.onrender.com (Render Free · Singapore · $0)
- API 문서: https://k-company-graph.onrender.com/docs
- 요금제 JSON: https://k-company-graph.onrender.com/v1/plans — 유료 플랜의 `checkout_url` 이 Polar.sh 결제 링크입니다.

| 플랜 | 결제 링크 (Polar.sh, 테스트 모드) |
|---|---|
| Starter $75/월 | https://buy.polar.sh/polar_cl_RpeMorV1Z0E3ZWoaNAgtmq9tUU8QVlQJjpIdF0dtzjG |
| Pro $225/월 | https://buy.polar.sh/polar_cl_hGt2X3ZZ47S22PP7wGzo5DY2nI9Ze7cIJAE2715A7G7 |
| Business $375/월 | https://buy.polar.sh/polar_cl_MlGpaDuarV6sEdGhlyjlDsJWK13mlKBXln6I64IZVA8 |

결제 시 발급되는 라이선스 키(`KCG-…`)는 `POST /v1/admin/keys` 의 `api_key` 필드로 등록하면
그대로 `X-API-Key` 로 쓸 수 있습니다.

> 무료 플랜은 15분 유휴 시 슬립하고, 재배포·재시작 때 SQLite(`/tmp`)가 초기화되어 API 키도 다시 발급해야 합니다.


```
GET /v1/companies/124-81-00998     → 국세청 영업상태 + OpenDART 공시 + 금융위 기업개황 + 나라장터 계약
POST /v1/watches                   → 이 사업자번호가 바뀌면 알려달라 (폐업, 새 공시, 새 계약)
```

---

## 1. 무엇을 파는가

| 소스 (공식) | 제공 데이터 | 키 |
|---|---|---|
| 국세청 사업자등록 상태조회 | 계속사업자 / 휴업 / 폐업, 과세유형, 폐업일 | data.go.kr |
| 금융감독원 OpenDART | 기업개황(법인명·대표자·설립일·상장시장), 최근 공시 | OpenDART |
| 금융위원회 기업기본정보 | 법인등록번호, 영문명, 소재지, 종업원 수, 표준산업분류 | data.go.kr |
| 조달청 나라장터(G2B) | **사업자번호로 정확히 매칭한** 공공계약 | data.go.kr |

한 응답에 4개 소스가 병합되고, 필드마다 어느 소스가 값을 줬는지(`provenance`)와
소스끼리 값이 다를 때 그 차이(`conflicts`)가 함께 나옵니다.

**핵심 상품은 웹훅입니다.** 거래처가 폐업했는지, 새 공시가 올라왔는지, 나라장터에 새 계약이
잡혔는지를 매일 직접 확인하는 대신, 등록해 두면 HMAC 서명된 이벤트가 날아옵니다.

| 플랜 | 월 요금 | USD | 월 호출 | 워치 | 공시·계약 | 캐시 우회 | 대량 조회 |
|---|---|---|---|---|---|---|---|
| Free | ₩0 | $0 | 1,000 | 1 | ✗ | ✗ | ✗ |
| Starter | ₩99,000 | $75 | 25,000 | 20 | ✓ | ✗ | ✗ |
| Pro | ₩299,000 | $225 | 150,000 | 100 | ✓ | ✓ | ✗ |
| Business | ₩499,000 | $375 | 600,000 | 500 | ✓ | ✓ | ✓ |

KRW가 기준 가격이고, USD는 Polar.sh 해외 결제용 금액입니다.

---

## 2. 5분 안에 돌려보기 (키 없이)

```bash
cd work/k-company-graph
docker build -t k-company-graph .

# 데모 모드: 실제 API 키 없이 번들 픽스처로 전체 흐름을 볼 수 있습니다.
docker run -p 8000:8000 \
  -e KCG_DEMO_MODE=1 \
  -e KCG_ADMIN_TOKEN=dev-admin-token \
  k-company-graph

curl -s localhost:8000/health

# API 키 발급 (관리자 토큰)
KEY=$(curl -s -X POST localhost:8000/v1/admin/keys \
  -H 'X-Admin-Token: dev-admin-token' -H 'content-type: application/json' \
  -d '{"label":"dev","plan":"starter"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["api_key"])')

# 통합 조회 (데모 기업: 123-45-67891)
curl -s -H "X-API-Key: $KEY" localhost:8000/v1/companies/123-45-67891 | python3 -m json.tool

# 변경 감시 등록
curl -s -X POST localhost:8000/v1/watches \
  -H "X-API-Key: $KEY" -H 'content-type: application/json' \
  -d '{"biz_no":"123-45-67891","callback_url":"https://hooks.example.com/kcg"}'

# 지금 변경 감지 실행
curl -s -X POST localhost:8000/v1/watches/<watch_id>/check -H "X-API-Key: $KEY"
```

문서: `http://localhost:8000/docs` · 스펙: `http://localhost:8000/openapi.json`

Docker 없이:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

실제 키 넣고 돌리기 → **[DEPLOY_KCOMPANY_KO.md](DEPLOY_KCOMPANY_KO.md)** (OpenDART 무료 키 발급,
data.go.kr 키 재사용, Render 배포, 크론 설정까지).

---

## 3. API 한눈에

| 메서드 | 경로 | 설명 | 필요 플랜 |
|---|---|---|---|
| GET | `/health` | 헬스 체크, 소스 키 설정 여부 | 공개 |
| GET | `/v1/plans` | 요금제 | 공개 |
| GET | `/v1/sources` | 소스 목록·활용신청 링크 | 공개 |
| GET | `/v1/companies/{biz_no}` | **통합 조회** (하이픈 허용, 체크섬 검증) | Free+ |
| GET | `/v1/companies/{biz_no}/disclosures` | 최근 공시 (DART) | Starter+ |
| GET | `/v1/companies/{biz_no}/contracts` | 최근 나라장터 계약 | Starter+ |
| POST | `/v1/companies/{biz_no}/dart-link` | DART 고유번호 연결(사업자번호 대조 후 저장) | Starter+ |
| POST | `/v1/companies/bulk` | 최대 20건 일괄 조회 | Business |
| POST | `/v1/watches` | 변경 감시 등록 (secret 1회 노출) | Free+ (1개) |
| GET | `/v1/watches` · `/{id}` | 목록·상세 | 본인 키 |
| PATCH | `/v1/watches/{id}` | 일시정지·주소·이벤트 필터 | 본인 키 |
| DELETE | `/v1/watches/{id}` | 삭제 | 본인 키 |
| POST | `/v1/watches/{id}/check` | 지금 감지 실행 (웹훅 즉시 발송) | 본인 키 |
| POST | `/v1/watches/{id}/test` | 테스트 이벤트 | 본인 키 |
| GET | `/v1/watches/{id}/events` · `/deliveries` | 감지 이벤트·전송 기록 | 본인 키 |
| GET | `/v1/usage` | 내 쿼터·워치 사용량 | 본인 키 |
| POST | `/v1/admin/keys` … | 키 발급·폐기·쿼터 초기화·일괄 점검 | `X-Admin-Token` |

### 사업자등록번호 검증

`000-00-00000`, `000 00 00000`, `0000000000` 모두 같은 번호로 정규화하고,
**국세청 체크섬**을 검증합니다. 체크섬이 틀리면 소스를 한 번도 호출하지 않고 `422`로 거절:

```json
{"error": {"code": "invalid_biz_no_checksum",
           "message": "사업자등록번호 체크섬이 맞지 않습니다. 번호를 다시 확인해 주세요."},
 "request_id": "req_1a2b3c4d5e6f7a8b"}
```

### 응답 헤더 (요금제·쿼터)

```
X-Plan: starter
X-Quota-Limit: 25000
X-Quota-Remaining: 24997
X-Quota-Resets-At: 2027-01-01
X-RateLimit-Limit: 120
X-Data-Sources: fsc,g2b,nts,opendart
X-Request-Id: req_...
```

---

## 4. 응답 예시

`samples/` 에 실제 실행 결과가 들어 있습니다 (데모 픽스처 기반).

```json
{
  "data": {
    "biz_no": "1234567891",
    "biz_no_formatted": "123-45-67891",
    "name": "(주)한빛테크",
    "corp_code": "00123456",
    "nts_status": "계속사업자",
    "tax_type": "부가가치세 일반과세자",
    "representative": "김도현",
    "address": "서울특별시 강남구 테헤란로 152",
    "industry": "응용 소프트웨어 개발 및 공급업",
    "employee_count": 42,
    "disclosures": [{"rcept_no": "...", "report_nm": "분기보고서 (2026.09)", "rcept_dt": "2026-11-14"}],
    "contracts": [{"cntrct_no": "R26TA01112233", "amount_krw": 185000000, "agency": "서울특별시"}],
    "signals": {"last_disclosure_date": "2026-11-14", "contract_amount_window_krw": 185000000},
    "provenance": {"name": "opendart", "industry": "fsc", "nts_status": "nts"},
    "conflicts": [{"field": "name", "chosen": "(주)한빛테크", "source": "opendart",
                   "others": {"fsc": "한빛테크 주식회사"}}],
    "risk_flags": ["source_disagreement"]
  },
  "meta": {
    "sources": [{"source": "nts", "status": "ok", "cached": false, "latency_ms": 41}, ...],
    "degraded": false,
    "attribution": "출처: 금융감독원 OpenDART, 국세청 사업자등록 상태조회, 조달청 나라장터(G2B), 금융위원회 기업기본정보 (data.go.kr)"
  }
}
```

소스 하나가 죽어도 200입니다. `meta.degraded: true` + 해당 소스 `status`가 `error|timeout|rate_limited`로
표시되고, `risk_flags`에 `nts_status_unverified` 같은 플래그가 붙습니다.

---

## 5. 웹훅

이벤트: `company.status_changed`, `company.tax_type_changed`, `company.name_changed`,
`company.address_changed`, `disclosure.new`, `contract.new`

등록 응답에서 `secret`이 **한 번만** 나옵니다. 서명 대상은 `"{t}.{raw_body}"`:

```
X-KCG-Event: company.status_changed
X-KCG-Delivery: dlv_9f3c...
X-KCG-Signature: t=1766000000,v1=8f2a...
```

검증 (Python):

```python
import hmac, hashlib, time

def verify(secret: str, header: str, body: bytes, tolerance: int = 300) -> bool:
    parts = dict(p.split("=", 1) for p in header.split(","))
    ts, sig = int(parts["t"]), parts["v1"]
    if abs(time.time() - ts) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)
```

검증 (Node):

```js
const crypto = require("crypto");
function verify(secret, header, body) {
  const parts = Object.fromEntries(header.split(",").map((p) => p.split("=")));
  const expected = crypto.createHmac("sha256", secret)
    .update(`${parts.t}.`).update(body).digest("hex");
  return crypto.timingSafeEqual(Buffer.from(expected), Buffer.from(parts.v1));
}
```

전송 정책: 2xx면 성공, 404/410은 재시도 없음, 그 외 5xx·타임아웃은 최대 3회(0.25s→0.5s).
모든 시도가 `GET /v1/watches/{id}/deliveries`에 남습니다.
콜백 주소는 https만 허용하고, 사설/루프백 IP는 SSRF 방어로 거부합니다.

---

## 6. 데이터 소스의 실제 한도 (제품 설계에 반영됨)

| 소스 | 실제 한도 (개발계정) | 대응 |
|---|---|---|
| OpenDART | 일 20,000건 | 기업개황+공시 2콜/조회, TTL 15분 캐시 |
| 국세청 상태조회 | 1회 100건 · 일 100만건 | 1건씩 호출, TTL 10분 캐시 |
| 금융위 기업기본정보 | 일 10,000건 | TTL 1시간 캐시 |
| 나라장터 개방표준서비스 | 계약체결일자 조회기간 **1일** (2026-11-10 강화), 일 10,000건 | 기본 3일 창(최대 7일), 100행×5페이지 상한, 창을 응답에 명시 |

`/v1/companies/{biz_no}` 응답의 `signals.contract_window`에 **이번 계약 조회가 실제로 본 기간**이
들어 있습니다. "새 계약"은 그 창 안에서 새로 나타난 계약이라는 뜻입니다.

### OpenDART 고유번호는 자동으로 붙습니다

DART는 사업자번호가 아니라 8자리 `corp_code`로 공시를 찾습니다. 이 서버는
`corpCode.xml`(전체 목록)을 하루에 한 번 받아 캐시하고, 금융위 기업개황이 준 법인명으로 후보를 찾은 뒤
**DART가 돌려준 `bizr_no`가 일치할 때만** 연결을 저장합니다. 이름만 같은 다른 회사에 붙지 않습니다.
수동 연결이 필요하면 `POST /v1/companies/{biz_no}/dart-link` (같은 검증).

---

## 7. 법적·개인정보 원칙

- **법인·사업자 데이터만** 다룹니다. 주민등록번호, 대표자 휴대전화, 담당자 연락처, 이메일은
  원천 응답에 있어도 **저장·응답하지 않습니다** (DART `phn_no/fax_no`, FSC `enpTlno/enpFxno`,
  G2B `rprsntCorpCeoNm/rprsntCorpContactTel` 는 파서에서 버립니다).
- 크롤링 없음. 공식 OpenAPI만 호출합니다.
- 공공데이터 이용허락범위 "제한 없음" + **출처 표시**. 모든 응답 `meta.attribution`과
  `X-Data-Attribution` 헤더에 출처를 넣습니다.
- 응답 `meta.disclaimer`: 법적 증명이 아닌 참고 자료임을 명시.
- 웹훅 시크릿과 API 키는 해시로만 저장하고, 로그에서 `crtfc_key=…`, `serviceKey=…`, 40자 키를 마스킹합니다
  (`tests/test_secrets.py`가 이걸 검증합니다).

---

## 8. 구조

```
app/
  main.py          FastAPI 앱, 에러 봉투, 요청 ID, 보안 헤더
  config.py        환경변수 (키는 여기서만 읽음)
  bizno.py         사업자번호 정규화 + 국세청 체크섬
  plans.py         요금제/쿼터/기능 게이트
  security.py      API 키 해시, 월 쿼터, 분당 레이트리밋, 관리자 토큰
  db.py            SQLite(SQLAlchemy): keys, watches, events, deliveries, dart_map
  cache.py         소스별 TTL 캐시 + single-flight
  http.py          업스트림 클라이언트 (시도당 타임아웃, 전체 예산, 재시도)
  sources/         nts.py · opendart.py · g2b.py · fsc.py  (각 소스 파서)
  dart_index.py    corpCode.xml 인덱스 + 사업자번호 대조
  merge.py         필드별 권위 병합, provenance, conflicts, risk_flags
  diff.py          스냅샷 비교 → 이벤트
  watches.py       워치 수명주기 + 감지 실행
  webhook.py       HMAC 서명, 재시도, SSRF 가드
  routers/         companies · watches · admin · meta
tests/             148개 (144 통과 · 4 live skip)
scripts/           create_key · run_checks · export_openapi · make_samples · smoke_server
```

테스트: `pytest` → 자세한 결과는 [TEST_RESULTS.md](TEST_RESULTS.md).

---

## 9. 아직 남은 것 (MVP 이후)

- **Polar.sh 결제 자동화**: 지금은 결제 확인 후 `POST /v1/admin/keys`로 키를 발급합니다.
  Polar 웹훅(`subscription.created`) → 키 발급/플랜 변경 자동화가 다음 단계입니다.
- **Postgres**: SQLite는 단일 인스턴스 전제입니다. 워커를 늘리면 Postgres로 바꾸고
  `KCG_DATABASE_URL`만 교체하면 됩니다.
- **이메일/Slack 알림**: 웹훅만으로 부족한 고객용 채널.
- **운영계정 전환**: data.go.kr 활용신청 시 운영계정도 함께 신청하면 호출 한도가 올라갑니다
  (금융위 데이터는 일 갱신이라 캐시 TTL 1시간으로 충분).
