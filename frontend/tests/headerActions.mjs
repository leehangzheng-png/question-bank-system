/**
 * 顶栏「更多」菜单助手。
 *
 * 全局导航重设计后，低频动作（题库包 / 标签 / 备份 / 记录）不再平铺在顶栏，
 * 而是收进「更多 ▾」下拉；页面跳转则变成顶部主导航的链接（role=link）。
 * 所以凡是要点这些动作的测试，都必须先打开菜单——这是该设计有意付出的代价。
 */
export async function openMoreActions(page) {
  await page.getByTestId('more-actions').click()
  const menu = page.locator('.el-dropdown-menu').last()
  await menu.waitFor({ state: 'visible' })
  return menu
}

async function menuItem(menu, name) {
  const byRole = menu.getByRole('menuitem', { name, exact: true })
  if (await byRole.count() > 0) return byRole.first()
  return menu.locator('.el-dropdown-menu__item').filter({ hasText: new RegExp('^' + name + '$') }).first()
}

export async function clickMoreAction(page, name) {
  const menu = await openMoreActions(page)
  await (await menuItem(menu, name)).click()
}

/** 读出菜单里当前可用的动作名，用于断言权限闸门（普通账号只应看到「标签」）。 */
export async function moreActionNames(page) {
  const menu = await openMoreActions(page)
  const names = await menu.locator('.el-dropdown-menu__item').allInnerTexts()
  // Element Plus 的下拉不吃 Escape，用再点一次触发器的方式关闭（click 即切换）。
  await page.getByTestId('more-actions').click()
  await menu.waitFor({ state: 'hidden' })
  return names.map(text => text.trim()).filter(Boolean)
}
/**
 * 窄屏（表格区 <1560px）下「难度 / 答案状态 / 收藏夹 / 标签」收在「更多筛选」里。
 * 测试要点这些控件，先展开；宽屏下已经是展开的，直接返回。
 * 必须等筛选栏挂载完再判断——刚 goto 完时按钮还没渲染，`count() === 0` 会被误当成宽屏。
 */
export async function openMoreFilters(page) {
  const panel = page.locator('[data-testid="filter-more"]')
  await page.locator('.filter-bar').waitFor()
  await page.waitForFunction(() => {
    const toggle = document.querySelector('[data-testid="more-filters"]')
    const more = document.querySelector('[data-testid="filter-more"]')
    return Boolean(toggle) || Boolean(more && getComputedStyle(more).display !== 'none')
  })
  if (await panel.isVisible()) return
  await page.locator('[data-testid="more-filters"]').click()
  await panel.waitFor({ state: 'visible' })
}
