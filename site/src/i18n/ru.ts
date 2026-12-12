import type { Dict } from './types';
import { localeHref } from '../lib/urls';

/**
 * Cross-links baked into this locale's copy at module-eval time (build
 * time). localeHref() derives the prefix from the locale literal, so a
 * translated dict only has to swap 'en' for its own locale — the actual
 * path prefix always comes from the localePrefixes single source of truth.
 */
const guideHref = localeHref('ru', 'vpn-on-steam-deck.html');
const landingFaqHref = `${localeHref('ru', '')}#faq`;

export const ru = {
  seo: {
    title: 'Xray Decky — VPN и прокси-клиент для Steam Deck',
    description:
      'Бесплатный VPN и прокси-клиент с открытым исходным кодом для Steam Deck (плагин Decky Loader). VLESS, VMess, Trojan, Shadowsocks, SOCKS5, Hysteria2, TUIC — режим TUN для игрового режима (Gaming Mode), подписки, kill switch, веб-панель администратора.',
  },

  nav: {
    ariaLabel: 'Основная навигация',
    skipToContent: 'Перейти к содержимому',
    langAriaLabel: 'Язык',
    features: 'Возможности',
    panel: 'Панель администратора',
    install: 'Установка',
    guide: 'Инструкция',
    changelog: 'Изменения',
    help: 'Помощь',
    donate: 'Поддержать',
    github: 'GitHub ↗',
  },

  hero: {
    badgeStable: 'СТАБИЛЬНАЯ V2',
    badgeContext: 'Steam Deck · Decky Loader · Открытый код',
    titleHtml: 'Настоящий прокси-клиент.<br>Прямо на вашем <span class="grad">Steam&nbsp;Deck</span>.',
    purpose:
      'VLESS · VMess · Trojan · Shadowsocks · SOCKS5 · Hysteria2 · TUIC — с REALITY и современными транспортами. Подписки с управляемым списком серверов, режим TUN, kill switch, статистика трафика в реальном времени — и полноценная веб-панель администратора, которую вы открываете с телефона.',
    ctaInstall: 'Установить плагин',
    ctaGithub: 'Смотреть на GitHub',
    statsAriaLabel: 'Факты о проекте',
    stats: [
      { countup: 7, label: 'поддерживаемых протоколов' },
      { countup: 385, label: 'тестов бэкенда' },
      { value: 'EN·RU', label: 'два языка' },
      { value: 'MIT', label: 'лицензия' },
    ],
    demoAriaLabel:
      'Анимированная демонстрация: плагин на Steam Deck рядом с веб-панелью администратора на телефоне',
    demo: {
      deckStatus: 'Отключено',
      enableConnection: 'Включить подключение',
      killSwitch: 'Kill switch',
      phonePill: 'ОФФЛАЙН',
      phoneStatus: 'Отключено',
      phoneSub: 'Прокси неактивен',
      connectingStatus: 'Подключение…',
      connectingPill: 'ПОДКЛЮЧЕНИЕ',
      connectingSub: 'Запуск xray-core',
      connectedStatus: 'Подключено',
      connectedPill: 'ПОДКЛЮЧЕНО',
      connectedSub: 'Трафик идёт через прокси',
    },
    demoCaption: 'Быстрый доступ на Deck · панель администратора на телефоне — подключение одним нажатием',
  },

  protocols: {
    ariaLabel: 'Поддерживаемые протоколы',
    chips: ['VLESS + REALITY', 'VMess', 'Trojan', 'Shadowsocks', 'SOCKS5', 'Hysteria2', 'TUIC'],
    note: 'Hysteria2 и TUIC работают на ядре sing-box, которое загружается по требованию',
  },

  featuresTitle: 'Всё, что должен уметь прокси-клиент',
  features: [
    {
      title: 'Импорт одной вставкой',
      html: 'Вставьте любую ссылку <code>vless://</code>, <code>vmess://</code>, <code>trojan://</code>, <code>ss://</code>, <code>socks://</code>, <code>hysteria2://</code> или <code>tuic://</code>, URL подписки, её тело в base64 — или целиком JSON-конфиг sing-box.',
    },
    {
      title: 'Подписки и список серверов',
      html: 'Мультисерверные подписки с квотой и сроком действия, редактируемыми названиями, ручным и <b>автоматическим обновлением по расписанию</b>. Вручную добавленные серверы всегда сохраняются при обновлении.',
    },
    {
      title: 'Проверка задержки',
      html: 'Пингуйте все серверы одновременно, смотрите результаты прямо в списке, переключайтесь одним нажатием — активное подключение автоматически переподключится через новый сервер.',
    },
    {
      title: 'Статистика трафика в реальном времени',
      html: 'Реальная скорость загрузки/отдачи и итоги сессии из API статистики xray — в карточке быстрого доступа и в виде живого графика в панели администратора.',
    },
    {
      title: 'Режим TUN',
      html: 'Пропускает <b>весь</b> системный трафик через прокси — единственный надёжный способ в игровом режиме (Gaming Mode), где Steam игнорирует настройки SOCKS. Переживает сон и пробуждение.',
    },
    {
      title: 'Kill switch с гарантированной очисткой',
      html: 'Блокирует трафик при обрыве прокси — и надёжно удаляет свои правила файрвола после этого. На всякий случай в комплект плагина входит скрипт восстановления.',
    },
    {
      title: 'Веб-панель администратора',
      html: 'Отсканируйте QR-код с Deck и управляйте всем с телефона: серверы, импорт/экспорт, настройки, обновления. Защищена токеном, с ограничением частоты запросов и переключателем доступа по локальной сети.',
    },
    {
      title: 'Отказоустойчивость по умолчанию',
      html: 'Супервизор процессов перезапускает упавшее ядро за секунды, маршруты восстанавливаются после сна, версии закреплены — и всё это покрыто 385 тестами бэкенда.',
    },
  ],

  panel: {
    titleHtml: 'Меню быстрого доступа — чтобы играть.<br>Панель — чтобы управлять.',
    introHtml:
      'QAM остаётся минималистичным: подключиться, выбрать сервер, посмотреть скорость. Для всего остального есть <b>веб-панель администратора в стиле Steam</b>, которую сам плагин раздаёт по HTTPS:',
    list: [
      'Дашборд с живым статусом и графиком скорости за две минуты',
      'Список серверов, отсортированный по задержке, с метками протокола и ядра',
      'Панель подписки: обновление, переименование, расписание автообновления, квота и срок действия',
      'Импорт чего угодно · экспорт любого сервера в виде ссылки или подписки',
      'Проверка обновлений плагина и его ядер — без телеметрии',
      'Английский и русский языки, переключаются на лету',
    ],
    securityHtml:
      '<b>Модель безопасности:</b> токен для каждой установки (сопряжение по QR), сравнение за постоянное время, ограничение частоты неудачных попыток входа, учётные данные никогда не отображаются в списках — и переключатель в QAM, ограничивающий доступ только Deck.',
  },

  install: {
    title: 'Установка',
    prereqTitle: 'Требования',
    prereqHtml: [
      'Steam Deck с установленным <a href="https://wiki.deckbrew.xyz/" target="_blank" rel="noopener">Decky Loader</a>',
      '<span class="badge-stable">STABLE</span> ветка v2 протестирована на реальном железе и используется ежедневно — если что-то всё же сломается, пожалуйста, <a href="https://github.com/VadimOnix/xray-decky/issues" target="_blank" rel="noopener">сообщите об этом</a>',
    ],
    methods: [
      {
        title: 'Способ 1 · Desktop Mode',
        stepsHtml: [
          'Переключитесь в Desktop Mode',
          'Скачайте <a href="https://raw.githubusercontent.com/VadimOnix/xray-decky/master/scripts/Install-Xray-Decky.desktop" target="_blank" rel="noopener">Install‑Xray‑Decky.desktop</a>',
          'Properties → Permissions → «Is executable»',
          'Запустите установщик двойным щелчком',
        ],
      },
      {
        title: 'Способ 2 · Скрипт в Konsole',
        stepsHtml: [
          'Переключитесь в Desktop Mode и откройте Konsole',
          'Выполните <code>curl -sSL https://raw.githubusercontent.com/VadimOnix/xray-decky/master/scripts/install-xray-decky.sh | bash</code>',
          'Скрипт проверит Decky Loader, скачает последний релиз и установит его',
        ],
      },
      {
        title: 'Способ 3 · Архив (zip)',
        stepsHtml: [
          'Скачайте zip-архив <a href="https://github.com/VadimOnix/xray-decky/releases/latest" target="_blank" rel="noopener">последнего релиза</a>',
          'Decky → Settings → Developer → Install Plugin from URL',
          'Вставьте URL zip-архива',
        ],
      },
    ],
    noteHtml:
      'Xray Decky <b>не публикуется в Decky Plugin Store</b> — устанавливайте его скриптом или zip-архивом релиза, как описано выше.',
    tunTitle: 'Зачем нужен режим TUN?',
    tunHtml:
      'В игровом режиме (Gaming Mode) Steam игнорирует системные настройки SOCKS — игры и системные службы обходят прокси стороной. <b>TUN создаёт виртуальный сетевой интерфейс, который маршрутизирует всё</b> — именно этот режим вам и нужен. Просто включите переключатель — маршруты и их очистку плагин берёт на себя.',
  },

  usageTitle: 'От нуля до прокси за три шага',
  usage: [
    {
      number: '1',
      title: 'Импорт',
      body: 'Вставьте ссылку или URL подписки в QAM — или отсканируйте QR-код и вставьте её с телефона. Каждый сервер из подписки сохраняется.',
    },
    {
      number: '2',
      title: 'Подключение',
      body: 'Один переключатель. Живой статус и скорость прямо в карточке быстрого доступа. Меняйте сервер в любой момент — переподключение произойдёт автоматически.',
    },
    {
      number: '3',
      title: 'Общесистемный охват',
      body: 'Включите режим TUN для покрытия игрового режима, при необходимости добавьте kill switch для строгой защиты от утечек, а остальным управляйте через веб-панель.',
    },
  ],

  faqTitle: 'Решение проблем',
  faq: [
    {
      q: 'Не удаётся подключиться',
      html: '<ul><li>Убедитесь, что ссылка или URL подписки корректны — невалидные ссылки отклоняются до того, как смогут сломать рабочий конфиг</li><li>Проверьте подключение к сети на вашем Steam Deck</li><li>Проверьте пинг серверов в списке и попробуйте самый быстрый</li></ul>',
    },
    {
      q: 'Режим TUN не работает',
      html: '<ul><li>Xray Decky запрашивает права root автоматически через Decky Loader — ручная настройка sudoers не требуется</li><li>Если после обновления SteamOS плагин сообщает об отсутствии прав, перезапустите Decky Loader (<code>sudo systemctl restart plugin_loader</code>) и снова включите TUN</li></ul>',
    },
    {
      q: 'Kill switch блокирует трафик',
      html: '<ul><li>Переподключите прокси — kill switch снимется автоматически</li><li>Или нажмите <b>Unblock traffic</b> в плагине / панели администратора</li><li>В крайнем случае выполните <code>sudo bash ~/homebrew/plugins/xray-decky/recover.sh</code> — скрипт безусловно восстановит сеть</li></ul>',
    },
    {
      q: 'Не открывается панель администратора с телефона',
      html: '<ul><li>Проверьте переключатель <b>Allow LAN access</b> в настройках QAM — в режиме «только Deck» панель намеренно недоступна с других устройств</li><li>Оба устройства должны быть в одной сети; примите предупреждение о самоподписанном сертификате</li><li>QR-код содержит токен для конкретной установки — используйте сопряжение сканированием, не вводите URL вручную</li></ul>',
    },
    {
      q: 'Отсутствует бинарник xray-core',
      html: '<ul><li>При следующем запуске плагин автоматически скачает закреплённую версию ядра заново</li><li>Нет сети? Скачайте вручную со страницы <a href="https://github.com/XTLS/Xray-core/releases" target="_blank" rel="noopener">релизов Xray-core</a> и поместите <code>xray-core</code>, <code>geoip.dat</code> и <code>geosite.dat</code> в <code>~/homebrew/data/xray-decky/bin/</code> (или <code>~/homebrew/plugins/xray-decky/bin/</code>)</li></ul>',
    },
    {
      q: 'Поддерживает ли Steam Deck VPN?',
      html: '<p>Из коробки — нет: SteamOS не поставляется с VPN-клиентом, а игровой режим игнорирует системные настройки прокси. Xray Decky добавляет его в виде плагина Decky Loader: режим TUN туннелирует весь системный трафик, поэтому он работает и в игровом режиме.</p>',
    },
    {
      q: 'Как пользоваться VPN в игровом режиме?',
      html: `<p>Установите плагин, импортируйте ссылку сервера, включите режим TUN и подключитесь — всё это прямо из меню быстрого доступа, без переключения в Desktop Mode. Подробная инструкция: <a href="${guideHref}">Настройка VPN на Steam Deck</a>.</p>`,
    },
    {
      q: 'Xray Decky — это настоящий VPN или прокси?',
      html: '<p>Технически это прокси-клиент (xray-core / sing-box) — но с режимом TUN он делает то же, что и VPN: виртуальный интерфейс пропускает каждый пакет системы через зашифрованный туннель. Без TUN он работает как SOCKS-прокси для Desktop Mode.</p>',
    },
  ],

  donate: {
    title: 'Поддержать проект',
    intro:
      'Xray Decky бесплатен и open source, разрабатывается в свободное время. Если плагин выручил вас во время игры — донат в криптовалюте поможет проекту жить. Все адреса ниже принадлежат автору.',
    copy: 'Копировать',
    copied: 'Скопировано',
  },

  footer: {
    links: ['GitHub', 'Изменения', 'Релизы', 'Сообщить о проблеме', 'Дорожная карта', 'Decky Loader', 'Xray-core'],
    copy: 'Xray Decky · Лицензия MIT · Сделано для Steam Deck',
  },

  guide: {
    seo: {
      title: 'Настройка VPN на Steam Deck (игровой режим) | Xray Decky',
      description:
        'Пошагово: установите VPN на Steam Deck с Decky Loader и Xray Decky — работает в игровом режиме благодаря TUN, без переключения в Desktop Mode.',
    },
    h1: 'Как настроить VPN на Steam Deck (включая игровой режим)',
    intro:
      'В SteamOS нет встроенного VPN-клиента, а в игровом режиме игры полностью игнорируют системные настройки прокси. Это руководство поможет настроить Xray Decky — бесплатный VPN- и прокси-плагин с открытым исходным кодом для Decky Loader — так, чтобы весь трафик туннелировался на уровне всей системы, не покидая игровой режим.',
    whyTun: {
      title: 'Зачем нужен именно TUN, а не просто прокси',
      body: 'В игровом режиме Steam игнорирует настройки SOCKS-прокси. Режим TUN создаёт виртуальный сетевой интерфейс, который перехватывает весь системный трафик — игры, обновления, голосовой чат — и направляет его через ваше зашифрованное подключение к серверу. Именно это заставляет его вести себя как VPN, а не как SOCKS-прокси, который игры попросту игнорируют.',
    },
    prereqTitle: 'Что вам понадобится',
    prereqHtml: [
      'Steam Deck (любая модель)',
      'Установленный <a href="https://wiki.deckbrew.xyz/" target="_blank" rel="noopener">Decky Loader</a>',
      'Ссылка сервера или подписка — <code>vless://</code>, <code>vmess://</code>, <code>trojan://</code>, <code>ss://</code>, <code>socks://</code>, <code>hysteria2://</code>, <code>tuic://</code> или URL подписки',
    ],
    stepsTitle: 'Пять шагов до работающего VPN',
    stepsHtml: [
      '<b>Установите Decky Loader</b> — следуйте инструкциям на <a href="https://wiki.deckbrew.xyz/" target="_blank" rel="noopener">deckbrew.xyz wiki</a>; пропустите шаг, если он уже установлен.',
      '<b>Установите Xray Decky</b> — в Desktop Mode запустите скрипт установки (<code>curl -sSL https://raw.githubusercontent.com/VadimOnix/xray-decky/master/scripts/install-xray-decky.sh | bash</code>) или поставьте zip-архив релиза через Decky → Settings → Developer → Install Plugin from URL. В Decky Plugin Store плагина нет.',
      '<b>Импортируйте сервер</b> — откройте карточку плагина в Quick Access и вставьте ссылку или URL подписки; либо отсканируйте QR-код и вставьте её с телефона.',
      '<b>Включите режим TUN</b> — один переключатель в настройках плагина; маршруты и их очистка выполняются автоматически. По желанию включите kill switch для строгой защиты от утечек.',
      '<b>Подключитесь и проверьте</b> — включите переключатель подключения и следите за скоростью в реальном времени в карточке; откройте в браузере Deck любую страницу магазина с гео-ограничением или сайт определения IP, чтобы убедиться в новом выходном IP.',
    ],
    troubleshootingTitle: 'Что-то не работает?',
    troubleshootingHtml: `Загляните в <a href="${landingFaqHref}">FAQ по решению проблем</a> на главной странице — там разобраны сбои подключения, режим TUN, kill switch и доступ к панели администратора. В крайнем случае выполните <code>sudo bash ~/homebrew/plugins/xray-decky/recover.sh</code> — скрипт безусловно восстановит сеть.`,
  },
} satisfies Dict;
