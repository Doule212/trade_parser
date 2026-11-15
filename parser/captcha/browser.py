"""Вставка решения в страницу и проверка результата.

Правило ТЗ §11: успешный клик не равен успешной операции. Поэтому слой только
записывает токен в те поля, которые страница читает при отправке, и возвращает
управление, а факт прохождения проверяет вызывающий код по содержимому
страницы — а не по наличию элемента на экране.
"""

import base64
from typing import Optional

from .base import CaptchaError, Challenge, Solution

SET_VALUE_JS = """
(args) => {
  const [selector, token] = args;
  if (!selector) { return 0; }
  const nodes = Array.from(document.querySelectorAll(selector));
  for (const node of nodes) {
    node.value = token;
    node.innerHTML = token;
    node.dispatchEvent(new Event('input', { bubbles: true }));
    node.dispatchEvent(new Event('change', { bubbles: true }));
  }
  return nodes.length;
}
"""

CALL_CALLBACK_JS = """
(token) => {
  let calls = 0;
  const fire = (fn) => { try { fn(token); calls += 1; } catch (error) { } };
  const walk = (node, depth) => {
    if (!node || typeof node !== 'object' || depth > 5) { return; }
    for (const key of Object.keys(node)) {
      let value;
      try { value = node[key]; } catch (error) { continue; }
      if (typeof value === 'function' && /(callback|success)/i.test(key)) {
        fire(value);
      } else if (value && typeof value === 'object') {
        walk(value, depth + 1);
      }
    }
  };
  if (window.___grecaptcha_cfg) { walk(window.___grecaptcha_cfg.clients, 0); }
  return calls;
}
"""


async def fetch_image(page, url: Optional[str]) -> Optional[str]:
    """Забирает картинку проверки в base64 через контекст браузера.

    Через браузер, а не отдельным клиентом: картинка часто отдаётся только
    с cookies текущей сессии.
    """
    if not url:
        return None
    try:
        response = await page.context.request.get(url)
        body = await response.body()
    except Exception as exc:
        raise CaptchaError(f"картинка проверки не получена: {exc}") from exc
    if not body:
        raise CaptchaError("картинка проверки пустая")
    return base64.b64encode(body).decode("ascii")


async def apply_solution(
    page,
    challenge: Challenge,
    solution: Solution,
    selector: str,
    submit_selector: Optional[str] = None,
) -> bool:
    """Записывает токен и, если задан, нажимает кнопку отправки."""
    token = solution.token
    if challenge.kind == "image":
        token = token.strip()

    filled = 0
    try:
        filled = int(await page.evaluate(SET_VALUE_JS, [selector, token]) or 0)
    except Exception as exc:
        raise CaptchaError(f"поле проверки не найдено ({selector}): {exc}") from exc

    if challenge.kind.startswith("recaptcha"):
        try:
            await page.evaluate(CALL_CALLBACK_JS, token)
        except Exception:
            # Колбэка может не быть: страница читает поле при отправке формы.
            pass

    if submit_selector:
        try:
            await page.click(submit_selector)
        except Exception as exc:
            raise CaptchaError(f"кнопка отправки не нажалась ({submit_selector}): {exc}") from exc

    return filled > 0
