function deleteOldEmails() {
  // 별표 표시된 중요 메일을 제외하려면 'older_than:1y -is:starred' 로 변경하세요.
  var searchQuery = 'older_than:1y';
  var batchSize = 100; // 한 번에 휴지통으로 이동 가능한 최대 개수
  var totalDeleted = 0;

  while (true) {
    var threads = GmailApp.search(searchQuery, 0, batchSize);
    if (threads.length === 0) {
      Logger.log('1년 이상 된 메일 정리가 모두 완료되었습니다.');
      break;
    }
    GmailApp.moveThreadsToTrash(threads);
    totalDeleted += threads.length;
    Logger.log(threads.length + '개의 대화를 휴지통으로 이동했습니다.');
  }

  if (totalDeleted > 0) {
    sendNtfyPush(
      '오래된 메일 정리 완료',
      '1년 이상 된 메일 ' + totalDeleted + '개를 휴지통으로 이동했습니다.',
      3,
      ['wastebasket']
    );
  }
}
function testGeminiApiKey() {
  const apiKey = (PropertiesService.getScriptProperties().getProperty('GEMINI_API_KEY') || '').trim();

  if (!apiKey) {
    Logger.log('실패: 스크립트 속성에 GEMINI_API_KEY가 비어 있습니다.');
    return;
  }

  // 신규 키에서 허용되는 3.x 계열 모델 (현재 혼잡한 3.8 대신 3.5-flash-lite 우선 시도)
  const models = ['gemini-3.5-flash-lite', 'gemini-3.8-flash'];
  const payload = {
    contents: [{ parts: [{ text: '연결 테스트입니다. "정상 작동합니다"라고만 답해주세요.' }] }]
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
        const data = JSON.parse(body);
        const reply = data.candidates[0].content.parts[0].text.trim();
        Logger.log('성공 (HTTP 200, 모델: ' + model + '): ' + reply);
        return;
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

  // 두 모델 모두 실패 시 현재 API 키로 호출 가능한 전체 모델 목록 출력
  logAvailableModels(apiKey);
}

function logAvailableModels(apiKey) {
  const res = UrlFetchApp.fetch('https://generativelanguage.googleapis.com/v1beta/models', {
    method: 'get',
    headers: { 'x-goog-api-key': apiKey },
    muteHttpExceptions: true
  });

  if (res.getResponseCode() === 200) {
    const list = JSON.parse(res.getContentText()).models || [];
    const usable = list
      .filter(function(m) {
        return (m.supportedGenerationMethods || []).indexOf('generateContent') !== -1;
      })
      .map(function(m) {
        return m.name.replace('models/', '');
      });
    Logger.log('현재 API 키로 호출 가능한 모델 목록: ' + usable.join(', '));
  } else {
    Logger.log('모델 목록 조회 실패: ' + res.getContentText());
  }
}

/**
 * ntfy 서버로 스마트폰 푸시 알림을 전송합니다.
 * 스크립트 속성(NTFY_SERVER, NTFY_TOPIC)에서 본인 설정을 읽어옵니다.
 */
function sendNtfyPush(title, message, priority, tags) {
  const props = PropertiesService.getScriptProperties();
  const server = (props.getProperty('NTFY_SERVER') || 'https://ntfy.sh').trim().replace(/\/+$/, '');
  const topic = (props.getProperty('NTFY_TOPIC') || '').trim();
  if (!topic) {
    Logger.log('[ntfy] NTFY_TOPIC이 설정되지 않아 알림을 건너뜁니다.');
    return;
  }
  const payload = {
    topic: topic,
    title: title || 'PersonalAssistant',
    message: message || '',
    priority: priority || 3
  };
  if (tags && tags.length > 0) {
    payload.tags = tags;
  }

  try {
    const res = UrlFetchApp.fetch(server, {
      method: 'post',
      contentType: 'application/json',
      payload: JSON.stringify(payload),
      muteHttpExceptions: true
    });
    Logger.log('[ntfy] 전송 결과 HTTP ' + res.getResponseCode() + ': ' + title);
  } catch (e) {
    Logger.log('[ntfy] 전송 실패: ' + e.message);
  }
}

/*
function testNtfyPush() {
  sendNtfyPush(
    'Apps Script 푸시 테스트',
    'Google Apps Script(GmailProject)에서 정상 전송되었습니다!',
    4,
    ['white_check_mark']
  );
}
*/
