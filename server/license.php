<?php
/**
 * AI101 — сервер лицензий (общий код доступа, лимит мест, привязка к машине).
 *
 * Запускается на любом PHP-хостинге. Состояние — license_state.json рядом.
 *
 * Вызов (POST, JSON):  {"code":"ВАШ-КОД","hwid":"<32hex>","name":"Иванов И.И."}
 * Ответ (JSON):        {"status":"ok"|"used"|"invalid"|"full"|"same_machine"|"rate_limited",
 *                        "message":"...","used":N,"limit":M,"name":"..."}
 *
 * Защита:
 *  - только POST + JSON (не светится в URL/истории);
 *  - hwid обязан быть 32 hex-символа (настоящий отпечаток машины) — нельзя забить лимит мусором;
 *  - не более MAX_ACTIVATIONS_PER_IP активаций с одного IP в сутки;
 *  - блокировка записи (flock) от гонки.
 */
require __DIR__ . '/lic_state.php';

const MAX_ACTIVATIONS_PER_IP = 5;    // активаций с одного IP в сутки
const MAX_BAD_CODE_PER_IP    = 20;   // неверных кодов с одного IP в сутки (антиперебор)
const DAY_WINDOW             = 86400;

// ---- читаем вход (POST JSON) ----
$raw = file_get_contents('php://input');
$in  = json_decode((string)$raw, true);
if (!is_array($in)) {
    echo json_encode(['status' => 'bad_request', 'message' => 'ожидается JSON']); exit;
}
$code = isset($in['code']) ? trim((string)$in['code']) : '';
$hwid = isset($in['hwid']) ? strtolower(trim((string)$in['hwid'])) : '';
$name = isset($in['name']) ? trim((string)$in['name']) : '';

// ---- hwid форма и имя ----
if (!plausible_hwid($hwid)) {
    echo json_encode(['status' => 'bad_request', 'message' => 'Некорректный идентификатор машины']); exit;
}
if ($name === '') {
    echo json_encode(['status' => 'bad_request', 'message' => 'Не указано имя']); exit;
}

// ---- блокировка + чтение ----
$lock = fopen(LOCK_FILE, 'c');
if ($lock) { flock($lock, LOCK_EX); }

$state = load_state();
$used  = $state['used'];
$limit = (int)$state['limit'];

// ---- код доступа + антиперебор: неверные попытки считаются по IP за сутки ----
$ip    = client_ip();
$ipday = (int)floor(time() / DAY_WINDOW);
$bad   = $state['bad_code'][$ip] ?? ['day' => 0, 'n' => 0];
if ($bad['day'] !== $ipday) { $bad = ['day' => $ipday, 'n' => 0]; }
if ($bad['n'] >= MAX_BAD_CODE_PER_IP) {
    if ($lock) { flock($lock, LOCK_UN); fclose($lock); }
    echo json_encode(['status' => 'rate_limited', 'message' => 'Слишком много неверных кодов — попробуйте завтра']); exit;
}
if ($code !== ACCESS_CODE) {
    $bad['n'] += 1;
    $state['bad_code'][$ip] = $bad;
    save_state($state);
    if ($lock) { flock($lock, LOCK_UN); fclose($lock); }
    echo json_encode(['status' => 'invalid', 'message' => 'Неверный код доступа']); exit;
}

// 1) та же машина уже активирована?
if (isset($used[$hwid])) {
    echo json_encode(['status' => 'same_machine', 'message' => 'Активировано на этом компьютере',
                      'used' => count($used), 'limit' => $limit, 'name' => $used[$hwid]]);
    if ($lock) { flock($lock, LOCK_UN); fclose($lock); } exit;
}

// 2) лимит активаций с одного IP в сутки (защита от забивания лимита)
$ip    = client_ip();
$ipday = (int)floor(time() / DAY_WINDOW);
$iplog = $state['ip_activations'] ?? [];
$ipslot = $iplog[$ip] ?? ['day' => 0, 'n' => 0];
if ($ipslot['day'] !== $ipday) { $ipslot = ['day' => $ipday, 'n' => 0]; }
if ($ipslot['n'] >= MAX_ACTIVATIONS_PER_IP) {
    if ($lock) { flock($lock, LOCK_UN); fclose($lock); }
    echo json_encode(['status' => 'rate_limited', 'message' => 'Слишком много активаций с этого адреса']); exit;
}
$ipslot['n'] += 1;
$iplog[$ip] = $ipslot;
$state['ip_activations'] = $iplog;

// 3) мест больше нет?
if (count($used) >= $limit) {
    save_state($state);
    if ($lock) { flock($lock, LOCK_UN); fclose($lock); }
    echo json_encode(['status' => 'full', 'message' => 'Места закончились',
                      'used' => count($used), 'limit' => $limit]); exit;
}

// 4) выдаём место
$used[$hwid] = $name;
$state['used'] = $used;
save_state($state);
if ($lock) { flock($lock, LOCK_UN); fclose($lock); }

echo json_encode(['status' => 'ok', 'message' => 'Место выдано',
                  'used' => count($used), 'limit' => $limit, 'name' => $name]);