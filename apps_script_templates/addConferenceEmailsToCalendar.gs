/**
 * 학회 메일을 찾아 PDF/포스터 이미지를 Gemini API(gemini-3.5-flash-lite / 3.8-flash)로 분석하고
 * 사전등록 마감일과 행사일(장소 및 네이버 지도 링크 포함)을 Google 캘린더에 자동 등록합니다.
 * 중복 학회 메일(재공지, 마감임박, 최종안내 등)은 최초 1건만 등록하고 무시합니다.
 */
function addConferenceEmailsToCalendar() {
  const apiKey = (PropertiesService.getScriptProperties().getProperty('GEMINI_API_KEY') || '').trim();
  const labelName = '캘린더등록완료';
  const label = GmailApp.getUserLabelByName(labelName) || GmailApp.createLabel(labelName);

  const searchQuery = '학회 (심포지엄 OR 학술대회 OR 연수강좌 OR 리뷰코스 OR 워크숍 OR 세미나 OR 사전등록) newer_than:7d -label:' + labelName;
  const threads = GmailApp.search(searchQuery, 0, 10);
  const calendar = CalendarApp.getDefaultCalendar();

  if (threads.length === 0) {
    Logger.log('새로 처리할 학회 메일이 없습니다.');
    return;
  }

  const addedSummaries = [];

  for (let i = 0; i < threads.length; i++) {
    const message = threads[i].getMessages()[0];
    const subject = message.getSubject();
    const htmlBody = message.getBody();
    const plainBody = message.getPlainBody();
    const mailLink = threads[i].getPermalink();

    let processedByGemini = false;

    // 1. Gemini API 멀티모달 분석 시도
    if (apiKey) {
      try {
        const mediaBlobs = collectMediaFromEmail(message, htmlBody);
        const info = extractInfoWithGemini(apiKey, subject, plainBody, mediaBlobs);

        if (info) {
          processedByGemini = true;

          if (!info.isConference) {
            Logger.log('행사 메일 아님(건너뜀): ' + subject);
            threads[i].addLabel(label);
            continue;
          }

          const eventName = info.eventName || subject;
          const location = cleanLocationText(info.location) || extractConferenceLocation(subject, plainBody);
          const baseDesc =
            '행사명: ' + eventName + '\n' +
            '등록기간: ' + (info.regPeriodText || '본문/첨부 확인') + '\n' +
            '행사일: ' + (info.eventDate || '미상') + '\n' +
            '메일 바로가기: ' + mailLink;
          const eventOptions = buildEventOptions(baseDesc, location);

          let addedAny = false;

          // 사전등록 마감일 등록 (3일 전, 1일 전 알림)
          if (info.regDeadline) {
            const regDate = parseDateString(info.regDeadline);
            if (regDate) {
              const regTitle = '[등록마감] ' + eventName;
              if (!isDuplicateEvent(calendar, regDate, regTitle)) {
                const ev = calendar.createAllDayEvent(regTitle, regDate, eventOptions);
                ev.addPopupReminder(4320); // 3일 전
                ev.addPopupReminder(1440); // 1일 전
                recordRegisteredConference(regDate, regTitle);
                addedSummaries.push(regTitle + ' (' + info.regDeadline + ')');
                Logger.log('등록마감 캘린더 추가: ' + eventName + ' (' + info.regDeadline + ')' + (location ? ' / 장소: ' + location : ''));
              } else {
                Logger.log('중복 학회 일정 건너뜀: ' + regTitle);
              }
              addedAny = true;
            }
          }

          // 학회 행사일 등록 (1일 전 알림)
          if (info.eventDate) {
            const evDate = parseDateString(info.eventDate);
            if (evDate) {
              const confTitle = '[학회] ' + eventName;
              if (!isDuplicateEvent(calendar, evDate, confTitle)) {
                const ev = calendar.createAllDayEvent(confTitle, evDate, eventOptions);
                ev.addPopupReminder(1440); // 1일 전
                recordRegisteredConference(evDate, confTitle);
                addedSummaries.push(confTitle + ' (' + info.eventDate + ')');
                Logger.log('행사일 캘린더 추가: ' + eventName + ' (' + info.eventDate + ')' + (location ? ' / 장소: ' + location : ''));
              } else {
                Logger.log('중복 학회 일정 건너뜀: ' + confTitle);
              }
              addedAny = true;
            }
          }

          // 행사 메일은 맞지만 날짜를 못 찾은 경우 확인용 일정 등록 (중복 제외)
          if (!addedAny) {
            const checkDate = message.getDate();
            const checkTitle = '[일정 확인 필요] ' + eventName;
            if (!isDuplicateEvent(calendar, checkDate, checkTitle) && !isRecentlyRegisteredConferenceName(eventName)) {
              const ev = calendar.createAllDayEvent(checkTitle, checkDate, eventOptions);
              ev.addPopupReminder(1440);
              recordRegisteredConference(checkDate, checkTitle);
              addedSummaries.push(checkTitle);
              Logger.log('날짜 미상(확인 필요 등록): ' + eventName);
            } else {
              Logger.log('중복 학회(날짜 미상) 건너뜀: ' + checkTitle);
            }
          }

          threads[i].addLabel(label);
        }
      } catch (e) {
        Logger.log('Gemini 분석 실패, 기본 방식으로 전환 (' + subject + '): ' + e.message);
      }
    }

    // 2. 기존 텍스트 정규식 방식 (API 키가 없거나 모든 모델 호출 실패 시 폴백)
    if (!processedByGemini) {
      const fallbackTitle = addEventByRegexFallback(calendar, message, subject, plainBody, mailLink);
      if (fallbackTitle) {
        addedSummaries.push(fallbackTitle);
      }
      threads[i].addLabel(label);
    }
  }

  if (addedSummaries.length > 0) {
    sendNtfyPush(
      '학회 일정 ' + addedSummaries.length + '건 캘린더 등록',
      addedSummaries.join('\n'),
      4,
      ['calendar']
    );
  }
}

/**
 * 학회 제목/이메일 제목에서 안내성 접두어, 괄호, 공백, 특수문자를 제거해 정규화된 비교 키를 생성합니다.
 */
function normalizeConferenceTitle(title) {
  let s = String(title || '').trim();
  if (!s) return '';

  // 앞쪽 Re:/Fwd:/FW:/답장:/전달: 및 괄호 접두어 반복 제거
  let prev;
  do {
    prev = s;
    s = s.replace(/^(?:(?:re|fwd|fw|답장|전달)\s*[:：]\s*)+/i, '').trim();
    s = s.replace(/^(?:\[[^\]]*\]|\([^)]*\)|【[^】]*】|<[^>]*>)\s*/, '').trim();
  } while (s !== prev);

  // 본문/중간에 포함된 안내성 괄호 태그 제거
  s = s.replace(/\[(?:안내|사전등록|마감임박|마감|재공지|최종|최종안내|공지|홍보|초대|긴급|알림|등록마감|학회|일정\s*확인\s*필요|D-\d+|\d차[^\]]*)\]/gi, ' ');
  s = s.replace(/\((?:안내|사전등록|마감임박|재공지|최종|최종안내|공지|홍보|D-\d+|\d차[^)]*)\)/gi, ' ');

  // 꼬리 안내문구 제거
  s = s.replace(/(?:사전등록\s*마감\s*임박|사전등록\s*안내|최종\s*안내|마감\s*임박|재공지|안내)$/gi, '');

  // 공백 및 특수문자 제거 후 소문자화
  return s.replace(/[^0-9a-zA-Z가-힣]/g, '').toLowerCase();
}

/**
 * 제목에서 비교용 핵심 토큰(2글자 이상 단어)을 추출합니다.
 */
function extractConferenceTokens(title) {
  let s = String(title || '').trim();
  if (!s) return [];

  let prev;
  do {
    prev = s;
    s = s.replace(/^(?:(?:re|fwd|fw|답장|전달)\s*[:：]\s*)+/i, '').trim();
    s = s.replace(/^(?:\[[^\]]*\]|\([^)]*\)|【[^】]*】|<[^>]*>)\s*/, '').trim();
  } while (s !== prev);

  s = s.replace(/[^0-9a-zA-Z가-힣]+/g, ' ').toLowerCase();
  const stopWords = {
    '안내': true, '사전등록': true, '마감임박': true, '마감': true, '재공지': true,
    '최종': true, '최종안내': true, '공지': true, '홍보': true, '개최': true,
    '등록마감': true, '일정': true, '확인': true, '필요': true, '초대': true,
    '알림': true, '긴급': true, 're': true, 'fwd': true, 'fw': true
  };

  const rawTokens = s.split(/\s+/);
  const seen = {};
  const result = [];
  for (let i = 0; i < rawTokens.length; i++) {
    const tok = rawTokens[i];
    if (tok.length < 2) continue;
    if (/^20\d{2}$/.test(tok)) continue; // 단순 연도는 오탐 방지를 위해 제외
    if (stopWords[tok] || seen[tok]) continue;
    seen[tok] = true;
    result.push(tok);
  }
  return result;
}

/**
 * 두 학회 일정 제목이 동일한 학회를 가리키는지 판별합니다.
 */
function isSimilarConferenceTitle(titleA, titleB) {
  const a = String(titleA || '').trim();
  const b = String(titleB || '').trim();
  if (!a || !b) return false;
  if (a === b) return true;

  const normA = normalizeConferenceTitle(a);
  const normB = normalizeConferenceTitle(b);
  if (normA && normB) {
    if (normA === normB) return true;
    const minLen = Math.min(normA.length, normB.length);
    if (minLen >= 4 && (normA.indexOf(normB) !== -1 || normB.indexOf(normA) !== -1)) {
      return true;
    }
  }

  const tokensA = extractConferenceTokens(a);
  const tokensB = extractConferenceTokens(b);
  if (tokensA.length >= 2 && tokensB.length >= 2) {
    const mapB = {};
    for (let i = 0; i < tokensB.length; i++) {
      mapB[tokensB[i]] = true;
    }
    let overlap = 0;
    for (let i = 0; i < tokensA.length; i++) {
      if (mapB[tokensA[i]]) overlap++;
    }
    if (overlap >= 2) return true;
  }

  return false;
}

/**
 * Date 객체를 'YYYY-MM-DD' 문자열로 변환합니다.
 */
function formatDateKey(date) {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, '0');
  const d = String(date.getDate()).padStart(2, '0');
  return y + '-' + m + '-' + d;
}

/**
 * ScriptProperties에 저장된 최근 등록 학회 목록('YYYY-MM-DD|정규화학회명')을 불러옵니다.
 */
function getRegisteredConferenceEntries() {
  try {
    const raw = PropertiesService.getScriptProperties().getProperty('REGISTERED_CONFERENCES');
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch (e) {
    return [];
  }
}

/**
 * 등록된 학회 일정을 ScriptProperties에 기록합니다 (최근 200건 유지).
 */
function recordRegisteredConference(date, title) {
  try {
    const norm = normalizeConferenceTitle(title);
    if (!date || !norm) return;
    const entry = formatDateKey(date) + '|' + norm;
    const list = getRegisteredConferenceEntries();
    if (list.indexOf(entry) === -1) {
      list.push(entry);
    }
    const trimmed = list.length > 200 ? list.slice(list.length - 200) : list;
    PropertiesService.getScriptProperties().setProperty('REGISTERED_CONFERENCES', JSON.stringify(trimmed));
  } catch (e) {
    Logger.log('등록 이력 저장 실패: ' + e.message);
  }
}

/**
 * 최근 등록 이력 중 동일한 학회명이 이미 존재하는지 확인합니다 (날짜 미상 중복 방지용).
 */
function isRecentlyRegisteredConferenceName(title) {
  const norm = normalizeConferenceTitle(title);
  if (!norm || norm.length < 4) return false;
  const list = getRegisteredConferenceEntries();
  for (let i = 0; i < list.length; i++) {
    const parts = String(list[i]).split('|');
    if (parts.length < 2) continue;
    const savedNorm = parts[1];
    if (!savedNorm) continue;
    if (savedNorm === norm) return true;
    const minLen = Math.min(savedNorm.length, norm.length);
    if (minLen >= 4 && (savedNorm.indexOf(norm) !== -1 || norm.indexOf(savedNorm) !== -1)) {
      return true;
    }
  }
  return false;
}

/**
 * 같은 날짜에 동일하거나 중복되는 학회 일정이 이미 등록되어 있는지 확인합니다.
 */
function isDuplicateEvent(calendar, date, title) {
  // 1) 해당 날짜의 기존 캘린더 일정과 비교
  const existing = calendar.getEventsForDay(date);
  for (let i = 0; i < existing.length; i++) {
    if (isSimilarConferenceTitle(existing[i].getTitle(), title)) {
      return true;
    }
  }

  // 2) ScriptProperties에 보관된 '날짜|정규화학회명' 이력과 비교
  const dateKey = formatDateKey(date);
  const normTitle = normalizeConferenceTitle(title);
  if (normTitle) {
    const list = getRegisteredConferenceEntries();
    for (let i = 0; i < list.length; i++) {
      const parts = String(list[i]).split('|');
      if (parts.length < 2 || parts[0] !== dateKey) continue;
      const savedNorm = parts[1];
      if (!savedNorm) continue;
      if (savedNorm === normTitle) return true;
      const minLen = Math.min(savedNorm.length, normTitle.length);
      if (minLen >= 4 && (savedNorm.indexOf(normTitle) !== -1 || normTitle.indexOf(savedNorm) !== -1)) {
        return true;
      }
    }
  }

  return false;
}

/**
 * 추출된 장소 문자열에서 불필요한 안내문/줄바꿈/공백을 정리해 네이버 지도 검색에 적합한 장소명(60자 이내)으로 다듬습니다.
 */
function cleanLocationText(rawLocation) {
  if (!rawLocation) return '';
  let s = String(rawLocation)
    .replace(/[\r\n\t]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();

  if (!s) return '';

  // 뒷부분 부가 안내문 제거
  s = s.replace(/\s*(?:※|\*|▶|☞|https?:\/\/|문의\s*[:：]|주차\s*안내|오시는\s*길|약도).*$/i, '').trim();

  // 불필요한 괄호 안내문 제거 (주차/교통/온라인/약도/문의/긴 설명 괄호 등)
  s = s.replace(/\((?:[^)]*(?:주차|지하철|버스|출구|온라인|오프라인|병행|약도|오시는|문의|무료|유료|현장|Zoom|유튜브|생중계)[^)]*)\)/gi, ' ');
  s = s.replace(/\([^)]{16,}\)/g, ' ');
  s = s.replace(/\[(?:[^\]]*(?:주차|온라인|약도|문의|안내)[^\]]*)\]/gi, ' ');

  // 앞뒤 구분자/특수문자 및 연속 공백 정리
  s = s.replace(/\s+/g, ' ').replace(/^[\s:：\-·•|,./]+|[\s:：\-·•|,./]+$/g, '').trim();

  if (!s || s.length < 2) return '';

  // 온라인 전용 또는 미정/무효 값 제외
  if (/^(?:온라인|online|zoom|줌|webinar|웨비나|유튜브|youtube|비대면|미정|미상|추후\s*공지|추후\s*안내|tbd|n\/a|null|없음)$/i.test(s)) {
    return '';
  }

  if (s.length > 60) {
    s = s.substring(0, 60).trim();
  }
  return s;
}

/**
 * 학회 이메일 본문/제목에서 개최 장소를 추출합니다.
 */
function extractConferenceLocation(subject, plainBody) {
  const body = String(plainBody || '');
  const fullText = String(subject || '') + '\n' + body;

  // 1) 명시적 라벨 뒤 텍스트 우선 추출
  const labelPatterns = [
    /(?:개최\s*장소|행사\s*장소|장\s*소|Venue|Location)\s*[:：\-]\s*([^\n\r]+)/i,
    /(?:■|●|◆|▶|•|-)?\s*(?:개최\s*장소|행사\s*장소|장소)\s+([^\n\r]+)/i
  ];

  for (let i = 0; i < labelPatterns.length; i++) {
    const m = fullText.match(labelPatterns[i]);
    if (m && m[1]) {
      const cleaned = cleanLocationText(m[1]);
      if (cleaned) return cleaned;
    }
  }

  // 2) 라벨이 없는 경우 대표적인 학회장 패턴 보조 추출 (줄바꿈을 넘지 않도록 제한)
  const venuePatterns = [
    /((?:(?:서울|부산|일산|고양|대구|광주|인천|송도|수원|대전|제주|경주)[ \t]+)?(?:코엑스|COEX|벡스코|BEXCO|킨텍스|KINTEX|엑스코|EXCO|김대중컨벤션센터|송도컨벤시아|수원컨벤션센터|대전컨벤션센터|제주국제컨벤션센터|ICC[ \t]*제주|백범김구기념관|세종대[ \t]*광개토관|세텍|SETEC|aT센터)(?:[ \t]+[가-힣A-Za-z0-9·\-]{1,12}){0,2})/i,
    /((?:[가-힣A-Za-z0-9·\-]{1,15}[ \t]*){1,3}(?:컨벤션센터|컨벤션홀|그랜드볼룸|호텔|Hotel|대강당|소강당|의과대학|의학관|임상강의실|병원[ \t]*대강당|병원[ \t]*강당|오디토리움|Auditorium)(?:[ \t]+[가-힣A-Za-z0-9·\-]{1,10}){0,1})/i
  ];

  for (let i = 0; i < venuePatterns.length; i++) {
    const m = fullText.match(venuePatterns[i]);
    if (m && m[1]) {
      const candidate = m[1].replace(/(?:에서|으로|에|을|를|이|가|은|는|의)?(?:\s*(?:열립니다|개최됩니다|진행됩니다|개최|진행|예정).*)$/i, '').replace(/(?:에서|으로|에)$/, '');
      const cleaned = cleanLocationText(candidate);
      if (cleaned) return cleaned;
    }
  }

  return '';
}

/**
 * 네이버 지도 검색 URL을 생성합니다.
 */
function buildNaverMapUrl(location) {
  return 'https://map.naver.com/p/search/' + encodeURIComponent(location);
}

/**
 * 캘린더 이벤트 생성 옵션(description + location + 네이버 지도 링크)을 구성합니다.
 */
function buildEventOptions(baseDesc, location) {
  const cleanLoc = cleanLocationText(location);
  if (cleanLoc) {
    const naverMapUrl = buildNaverMapUrl(cleanLoc);
    const fullDesc = (baseDesc ? baseDesc + '\n' : '') +
      '📍 장소: ' + cleanLoc + '\n' +
      '🗺️ 네이버 지도: ' + naverMapUrl;
    return {
      description: fullDesc,
      location: cleanLoc
    };
  }
  return {
    description: baseDesc || ''
  };
}

/**
 * 기존 정규식 기반 날짜 추출 및 캘린더 등록 (폴백용)
 */
function addEventByRegexFallback(calendar, message, subject, plainBody, mailLink) {
  const dateRegex = /(202[6-9])\s*[.\-\/년]\s*(\d{1,2})\s*[.\-\/월]\s*(\d{1,2})/;
  const match = (subject + ' ' + plainBody).match(dateRegex);

  let eventDate;
  let eventTitle = subject;

  if (match) {
    eventDate = new Date(parseInt(match[1], 10), parseInt(match[2], 10) - 1, parseInt(match[3], 10));
  } else {
    eventDate = message.getDate();
    eventTitle = '[일정 확인 필요] ' + subject;
  }

  if (!isDuplicateEvent(calendar, eventDate, eventTitle)) {
    const location = extractConferenceLocation(subject, plainBody);
    const baseDesc = '메일 바로가기: ' + mailLink + '\n\n' + plainBody.substring(0, 500);
    const eventOptions = buildEventOptions(baseDesc, location);
    const event = calendar.createAllDayEvent(eventTitle, eventDate, eventOptions);
    event.addPopupReminder(1440); // 1일 전
    event.addPopupReminder(4320); // 3일 전
    recordRegisteredConference(eventDate, eventTitle);
    Logger.log('기본 방식 캘린더 등록 완료: ' + eventTitle + (location ? ' / 장소: ' + location : ''));
    return eventTitle;
  }
  Logger.log('중복 학회 일정 건너뜀(폴백): ' + eventTitle);
  return null;
}

/**
 * 메일 첨부파일, HTML 다운로드 링크(PDF/JPG/PNG), 본문 포스터 이미지를 수집합니다.
 */
function collectMediaFromEmail(message, htmlBody) {
  const blobs = [];
  const maxFiles = 2;

  // 1) 일반 첨부파일
  const attachments = message.getAttachments();
  for (let i = 0; i < attachments.length && blobs.length < maxFiles; i++) {
    const type = attachments[i].getContentType();
    if (type === 'application/pdf' || type.indexOf('image/') === 0) {
      blobs.push(attachments[i]);
    }
  }

  // 2) HTML 내 PDF/이미지 다운로드 링크
  const hrefRegex = /href=["'](https?:\/\/[^"']+(?:\.pdf|\.jpg|\.jpeg|\.png|download\.php[^"']*))["']/gi;
  let match;
  while ((match = hrefRegex.exec(htmlBody)) !== null && blobs.length < maxFiles) {
    const url = match[1].replace(/&amp;/g, '&');
    if (url.toLowerCase().indexOf('.xlsx') !== -1 || url.toLowerCase().indexOf('.hwp') !== -1) continue;
    const blob = fetchValidMediaBlob(url);
    if (blob) blobs.push(blob);
  }

  // 3) 본문 <img> 포스터 이미지 (20KB 이상)
  if (blobs.length === 0) {
    const imgRegex = /<img[^>]+src=["'](https?:\/\/[^"']+)["']/gi;
    while ((match = imgRegex.exec(htmlBody)) !== null && blobs.length < maxFiles) {
      const url = match[1].replace(/&amp;/g, '&');
      const blob = fetchValidMediaBlob(url, 20000);
      if (blob) blobs.push(blob);
    }
  }

  return blobs;
}

/**
 * URL에서 PDF 또는 이미지 Blob을 내려받습니다.
 */
function fetchValidMediaBlob(url, minBytes) {
  try {
    const res = UrlFetchApp.fetch(url, { muteHttpExceptions: true, followRedirects: true });
    if (res.getResponseCode() !== 200) return null;

    const blob = res.getBlob();
    const bytes = blob.getBytes().length;
    if (bytes > 10 * 1024 * 1024) return null;
    if (minBytes && bytes < minBytes) return null;

    let mimeType = blob.getContentType() || '';
    if (mimeType === 'application/octet-stream') {
      if (url.toLowerCase().indexOf('.pdf') !== -1) mimeType = 'application/pdf';
      else if (url.toLowerCase().indexOf('.png') !== -1) mimeType = 'image/png';
      else if (url.toLowerCase().indexOf('.jpg') !== -1 || url.toLowerCase().indexOf('.jpeg') !== -1) mimeType = 'image/jpeg';
    }

    if (mimeType === 'application/pdf' || mimeType.indexOf('image/') === 0) {
      blob.setContentType(mimeType);
      return blob;
    }
  } catch (e) {
    Logger.log('다운로드 실패 (' + url + '): ' + e.message);
  }
  return null;
}

/**
 * Gemini API를 호출해 JSON 형태로 일정 정보를 추출합니다.
 */
function extractInfoWithGemini(apiKey, subject, plainBody, mediaBlobs) {
  const models = ['gemini-3.5-flash-lite', 'gemini-3.8-flash'];

  const prompt =
    '다음 학회 메일 본문과 첨부된 포스터/PDF를 분석하여 JSON으로만 응답하세요.\n' +
    '- 일반 법령 공지, 채용 공고 등 학술 행사가 아니면 isConference를 false로 하세요.\n' +
    '- 날짜는 반드시 YYYY-MM-DD 형식(예: 2026-12-05)으로 작성하고, 찾을 수 없으면 null로 하세요.\n' +
    '- regDeadline은 사전등록 마감일(여러 개면 가장 빠른 마감일)입니다.\n' +
    '- regPeriodText는 원문에 적힌 등록기간 문자열 요약입니다.\n' +
    '- location은 행사 개최 장소명(예: 서울 코엑스 3층 오디토리움, 부산 벡스코 등 60자 이내)이며, 온라인 전용이거나 찾을 수 없으면 null로 하세요.\n\n' +
    'JSON 스키마:\n' +
    '{"isConference": boolean, "eventName": string, "eventDate": string|null, "regDeadline": string|null, "regPeriodText": string|null, "location": string|null}\n\n' +
    '메일 제목: ' + subject + '\n' +
    '메일 본문:\n' + plainBody.substring(0, 1500);

  const parts = [{ text: prompt }];
  for (let i = 0; i < mediaBlobs.length; i++) {
    parts.push({
      inline_data: {
        mime_type: mediaBlobs[i].getContentType(),
        data: Utilities.base64Encode(mediaBlobs[i].getBytes())
      }
    });
  }

  const payload = {
    contents: [{ parts: parts }],
    generationConfig: {
      responseMimeType: 'application/json',
      temperature: 0.1
    }
  };

  for (let m = 0; m < models.length; m++) {
    const model = models[m];
    const endpoint = 'https://generativelanguage.googleapis.com/v1beta/models/' + model + ':generateContent';

    for (let attempt = 1; attempt <= 2; attempt++) {
      const response = UrlFetchApp.fetch(endpoint, {
        method: 'post',
        contentType: 'application/json',
        headers: { 'x-goog-api-key': apiKey },
        payload: JSON.stringify(payload),
        muteHttpExceptions: true
      });

      const code = response.getResponseCode();
      const body = response.getContentText();

      if (code === 200) {
        const json = JSON.parse(body);
        const text = json.candidates[0].content.parts[0].text;
        return JSON.parse(text);
      }

      if (code === 503 || code === 429) {
        Logger.log(model + ' 혼잡 (HTTP ' + code + '), 재시도 중... (' + attempt + '/2)');
        Utilities.sleep(2000);
        continue;
      }

      Logger.log(model + ' 오류 (HTTP ' + code + '): ' + body);
      break;
    }
  }

  throw new Error('사용 가능한 모든 Gemini 모델 호출에 실패했습니다.');
}

/**
 * 'YYYY-MM-DD' 문자열을 Date 객체로 변환합니다.
 */
function parseDateString(dateStr) {
  const m = String(dateStr).match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return null;
  return new Date(parseInt(m[1], 10), parseInt(m[2], 10) - 1, parseInt(m[3], 10));
}

/**
 * NAS 포스트잇(nas-worker)에서 보내는 일정을 Google 캘린더에 등록/삭제하는 웹훅
 */
function doPost(e) {
  try {
    const data = JSON.parse((e && e.postData && e.postData.contents) || '{}');
    const expectedSecret = (PropertiesService.getScriptProperties().getProperty('CALENDAR_WEBHOOK_SECRET') || '').trim();
    if (expectedSecret && data.secret !== expectedSecret) {
      return ContentService.createTextOutput(JSON.stringify({ ok: false, error: 'unauthorized' }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    const action = String(data.action || 'create').trim().toLowerCase();
    const calendar = CalendarApp.getDefaultCalendar();

    // 1) 일정 삭제
    if (action === 'delete') {
      const eventId = String(data.eventId || '').trim();
      const dateStr = String(data.date || '').trim();
      const title = String(data.title || '').trim();
      let deleted = false;

      if (eventId) {
        const ev = calendar.getEventById(eventId);
        if (ev) {
          ev.deleteEvent();
          deleted = true;
        }
      }
      if (!deleted && dateStr && title) {
        const evDate = parseDateString(dateStr);
        if (evDate) {
          const events = calendar.getEventsForDay(evDate);
          for (let i = 0; i < events.length; i++) {
            if (events[i].getTitle() === title) {
              events[i].deleteEvent();
              deleted = true;
              break;
            }
          }
        }
      }
      return ContentService.createTextOutput(JSON.stringify({ ok: true, deleted: deleted }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    // 2) 일정 등록
    const title = String(data.title || '').trim();
    const dateStr = String(data.date || '').trim();
    const description = String(data.description || '').trim();
    const location = String(data.location || '').trim();

    if (!title || !dateStr) {
      return ContentService.createTextOutput(JSON.stringify({ ok: false, error: 'title_and_date_required' }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    const evDate = parseDateString(dateStr);
    if (!evDate) {
      return ContentService.createTextOutput(JSON.stringify({ ok: false, error: 'invalid_date' }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    const existing = calendar.getEventsForDay(evDate);
    for (let i = 0; i < existing.length; i++) {
      if (existing[i].getTitle() === title) {
        return ContentService.createTextOutput(JSON.stringify({ ok: true, duplicate: true, eventId: existing[i].getId() }))
          .setMimeType(ContentService.MimeType.JSON);
      }
    }

    const eventOptions = { description: description };
    if (location) {
      eventOptions.location = location;
    }

    const timeStr = String(data.time || '').trim();
    const timeMatch = timeStr.match(/^(\d{1,2}):(\d{2})$/);
    let ev;
    if (timeMatch) {
      const hh = parseInt(timeMatch[1], 10);
      const mm = parseInt(timeMatch[2], 10);
      const startDt = new Date(evDate.getFullYear(), evDate.getMonth(), evDate.getDate(), hh, mm, 0);
      const endDt = new Date(startDt.getTime() + 60 * 60 * 1000);
      ev = calendar.createEvent(title, startDt, endDt, eventOptions);
    } else {
      ev = calendar.createAllDayEvent(title, evDate, eventOptions);
    }
    ev.removeAllReminders();
    const reminderMin = (data.reminderMinutes !== undefined && data.reminderMinutes !== null)
      ? Number(data.reminderMinutes)
      : 4320;
    if (!isNaN(reminderMin) && reminderMin > 0) {
      ev.addPopupReminder(Math.min(Math.floor(reminderMin), 40320));
    }

    return ContentService.createTextOutput(JSON.stringify({ ok: true, created: true, eventId: ev.getId() }))
      .setMimeType(ContentService.MimeType.JSON);
  } catch (err) {
    return ContentService.createTextOutput(JSON.stringify({ ok: false, error: String(err) }))
      .setMimeType(ContentService.MimeType.JSON);
  }
}
