# JONR 로봇청소기 지도 (Home Assistant 통합)

Shows the map and current room of a JONR P20 Pro robot vacuum (Xiaomi cloud, model `xtl.vacuum.*`) in Home Assistant.

공식 Xiaomi Home 통합으로 추가한 JONR 로봇청소기의 **지도 이미지**와 **현재 위치(방)** 를 보여 줍니다. 비공식이며 Xiaomi 클라우드가 필요합니다.

## 만드는 것

| 엔티티 | 내용 |
|---|---|
| `image.*_지도` | 방마다 색을 칠한 지도, 청소 경로, 충전대와 로봇 위치 |
| `sensor.*_위치` | `충전대`, 방 이름, 또는 `이동 중`. 속성: 지도 갱신 시각, 방 목록, 지도 면적(m²), 좌표 |

청소 중이거나 충전대로 돌아가는 중에는 15초마다, 그 밖에는 30분마다 지도를 새로 받습니다.

## 필요한 것

- Home Assistant 2026.12 이상
- 공식 **Xiaomi Home** 통합으로 청소기를 먼저 추가해 둘 것 (지도 요청 버튼과 이벤트 엔티티를 씁니다)
- 휴대폰의 **Mi Home 앱** (QR 로그인용)

## 설치

**HACS:** 사용자 지정 저장소에 `https://github.com/dduneon/ha-jonr-vacuum-map`를 "Integration"으로 추가하고 설치한 뒤 재시작합니다.
**직접 설치:** `custom_components/jonr_map` 폴더를 `/config/custom_components/`에 복사하고 재시작합니다.

그다음 설정 > 기기 및 서비스 > 통합 구성 요소 추가 > "JONR 로봇청소기 지도"를 고르면 QR 코드가 나옵니다. Mi Home 앱으로 스캔하면 끝입니다.

## 왜 별도 로그인이 필요한가

지도 파일은 Xiaomi Home 통합이 쓰는 OAuth API로는 받을 수 없고, Mi Home 앱과 같은 API(서명된 요청)로만 받을 수 있습니다. 그래서 QR로 앱 로그인을 한 번 더 합니다.

- 비밀번호는 입력하지 않습니다. 로그인 결과 토큰(passToken)만 HA 설정에 저장되고, 만료되면 자동으로 갱신합니다. 갱신이 실패하면 HA가 다시 로그인을 요청합니다.
- 토큰은 Xiaomi 계정에 접근할 수 있으므로 HA 백업 파일은 비밀번호처럼 다뤄 주세요.

## 한계

- JONR P20 Pro(Singapore 서버)에서만 확인했습니다. 다른 지역 서버는 엔티티 이름으로 짐작하며 확인하지 않았습니다.
- 지도 방향이 앱과 다를 수 있습니다.

## 테스트

```bash
pip install pytest-homeassistant-custom-component pycryptodome lz4
pytest -o asyncio_mode=auto tests
```

## 출처

지도 형식(XTL)과 로그인 방식은 아래 프로젝트를 참고해 새로 작성했습니다. 라이선스 원문은 `THIRD_PARTY_LICENSE`에 있습니다.

- [moriceh/jonr-vac](https://github.com/moriceh/jonr-vac) (MIT)
- [jonatanpolak/ha-jonr-vacuum](https://github.com/jonatanpolak/ha-jonr-vacuum) (MIT)
- [xrogers/…Xiaomi-Cloud-Map-Extractor-jonrp20](https://github.com/xrogers/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor-jonrp20) (MIT)

Xiaomi, JONR와 관계없는 비공식 프로젝트입니다.
