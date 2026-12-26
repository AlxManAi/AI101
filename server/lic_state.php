<?php
/**
 * AI101 — общая логика состояния лицензий (используется license.php и proxy_ai.php).
 *
 * Состояние хранится в license_state.php: первая строка «<?php ... exit; ?>»
 * не даёт открыть файл по прямой ссылке (в отличие от JSON), а данные после
 * неё читаются как обычный JSON.
 */
header('Content-Type: application/json; charset=utf-8');

// ---- настройки ----
// Секреты — в config.php рядом (образец: config.example.php); в репозиторий он не входит.
$AI101_CFG = is_file(__DIR__ . '/config.php') ? @include __DIR__ . '/config.php' : [];
if (!is_array($AI101_CFG)) $AI101_CFG = [];

define('ACCESS_CODE', (string)($AI101_CFG['access_code'] ?? 'CHANGE-ME'));   // общий код доступа
define('SEAT_LIMIT', (int)($AI101_CFG['seat_limit'] ?? 60));                 // лимит мест
define('STATE_FILE', __DIR__ . '/license_state.php');
define('LOCK_FILE',  __DIR__ . '/lic_state.lock');
const STATE_GUARD = "<?php http_response_code(403); exit; ?>\n";

function load_state(): array {
    $data = [];
    if (file_exists(STATE_FILE)) {
        $raw = (string)@file_get_contents(STATE_FILE);
        $pos = strpos($raw, "?>\n");
        if ($pos !== false) {
            $data = json_decode(substr($raw, $pos + 3), true);
        }
    }
    if (!is_array($data)) $data = [];
    if (!isset($data['used'])      || !is_array($data['used']))      $data['used']      = [];
    if (!isset($data['limit'])     || !is_numeric($data['limit']))  $data['limit']     = SEAT_LIMIT;
    if (!isset($data['ratelimit']) || !is_array($data['ratelimit'])) $data['ratelimit'] = [];
    return $data;
}

function save_state(array $data): void {
    $json = json_encode($data, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT);
    @file_put_contents(STATE_FILE, STATE_GUARD . $json, LOCK_EX);
}

/** Правдоподобный ли hwid (защита от забивания лимита случайными строками). */
function plausible_hwid(string $hwid): bool {
    // реальный отпечаток — sha256-хвост 32 hex-символа (см. licensing.hardware_id)
    return (bool)preg_match('/^[0-9a-f]{32}$/', $hwid);
}

/** Адрес клиента (только REMOTE_ADDR: X-Forwarded-* подделываются). */
function client_ip(): string {
    return isset($_SERVER['REMOTE_ADDR']) ? (string)$_SERVER['REMOTE_ADDR'] : '';
}
