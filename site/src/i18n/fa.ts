import type { Dict } from './types';
import { localeHref } from '../lib/urls';

/**
 * Cross-links baked into this locale's copy at module-eval time (build
 * time). localeHref() derives the prefix from the locale literal, so a
 * translated dict only has to swap 'en' for its own locale — the actual
 * path prefix always comes from the localePrefixes single source of truth.
 */
const guideHref = localeHref('fa', 'vpn-on-steam-deck.html');
const landingFaqHref = `${localeHref('fa', '')}#faq`;

export const fa = {
  seo: {
    title: 'Xray Decky — کلاینت VPN و پروکسی برای Steam Deck',
    description:
      'کلاینت VPN و پروکسی رایگان و متن‌باز برای Steam Deck (افزونه Decky Loader). VLESS، VMess، Trojan، Shadowsocks، SOCKS5، Hysteria2، TUIC — حالت TUN برای حالت گیمینگ، اشتراک، کیل سوییچ، پنل مدیریت وب.',
  },

  nav: {
    ariaLabel: 'ناوبری اصلی',
    skipToContent: 'پرش به محتوا',
    langAriaLabel: 'زبان',
    features: 'امکانات',
    panel: 'پنل مدیریت',
    install: 'نصب',
    guide: 'راهنما',
    changelog: 'تغییرات',
    help: 'کمک',
    donate: 'حمایت مالی',
    github: 'GitHub ↗',
  },

  hero: {
    badgeStable: 'پایدار V2',
    badgeContext: 'Steam Deck · Decky Loader · متن‌باز',
    titleHtml: 'یک کلاینت پروکسی واقعی.<br>روی <span class="grad">Steam&nbsp;Deck</span> خودتان.',
    purpose:
      'VLESS · VMess · Trojan · Shadowsocks · SOCKS5 · Hysteria2 · TUIC — همراه با REALITY و ترنسپورت‌های مدرن. اشتراک با فهرست سرور مدیریت‌شده، حالت TUN، کیل سوییچ، آمار زنده ترافیک — و یک پنل مدیریت وب کامل که از گوشی خود باز می‌کنید.',
    ctaInstall: 'نصب افزونه',
    ctaGithub: 'مشاهده در GitHub',
    statsAriaLabel: 'آمار پروژه',
    stats: [
      { countup: 7, label: 'پروتکل پشتیبانی‌شده' },
      { countup: 385, label: 'تست بک‌اند' },
      { value: 'EN·RU', label: 'دو زبان' },
      { value: 'MIT', label: 'مجوز' },
    ],
    demoAriaLabel: 'دموی متحرک: افزونه روی Steam Deck در کنار پنل مدیریت وب روی گوشی',
    demo: {
      deckStatus: 'قطع شده',
      enableConnection: 'فعال‌سازی اتصال',
      killSwitch: 'کیل سوییچ',
      phonePill: 'آفلاین',
      phoneStatus: 'قطع شده',
      phoneSub: 'پروکسی غیرفعال است',
      connectingStatus: 'در حال اتصال…',
      connectingPill: 'اتصال',
      connectingSub: 'راه‌اندازی xray-core',
      connectedStatus: 'متصل',
      connectedPill: 'متصل',
      connectedSub: 'ترافیک از طریق پروکسی مسیریابی می‌شود',
    },
    demoCaption: 'دسترسی سریع روی Deck · پنل مدیریت روی گوشی — اتصال با یک ضربه',
  },

  protocols: {
    ariaLabel: 'پروتکل‌های پشتیبانی‌شده',
    chips: ['VLESS + REALITY', 'VMess', 'Trojan', 'Shadowsocks', 'SOCKS5', 'Hysteria2', 'TUIC'],
    note: 'Hysteria2 / TUIC روی هسته sing-box اجرا می‌شوند که در صورت نیاز دانلود می‌شود',
  },

  featuresTitle: 'هر آنچه یک کلاینت پروکسی باید داشته باشد',
  features: [
    {
      title: 'وارد کردن با یک بار پیست',
      html: 'هر لینک <code>vless://</code>، <code>vmess://</code>، <code>trojan://</code>، <code>ss://</code>، <code>socks://</code>، <code>hysteria2://</code> یا <code>tuic://</code>، یک URL اشتراک، محتوای base64 آن — یا کل یک پیکربندی JSON از sing-box را پیست کنید.',
    },
    {
      title: 'اشتراک‌ها و فهرست سرورها',
      html: 'اشتراک‌های چندسروری با سهمیه و تاریخ انقضا، نام‌های قابل ویرایش، به‌روزرسانی دستی و <b>خودکار طبق زمان‌بندی</b>. سرورهایی که به‌صورت دستی اضافه شده‌اند همیشه پس از به‌روزرسانی باقی می‌مانند.',
    },
    {
      title: 'تست تأخیر (Latency)',
      html: 'همه سرورها را هم‌زمان پینگ کنید، نتایج را در همان فهرست ببینید و با یک ضربه جابه‌جا شوید — اتصال فعال به‌طور خودکار از طریق سرور جدید دوباره وصل می‌شود.',
    },
    {
      title: 'آمار زنده ترافیک',
      html: 'سرعت واقعی دانلود/آپلود و مجموع ترافیک نشست از API آماری xray — هم در کارت دسترسی سریع و هم به‌صورت نمودار زنده در پنل مدیریت.',
    },
    {
      title: 'حالت TUN',
      html: '<b>تمام</b> ترافیک سیستم را از طریق پروکسی مسیریابی می‌کند — تنها روش قابل‌اعتماد در حالت گیمینگ (Gaming Mode)، جایی که Steam تنظیمات SOCKS را نادیده می‌گیرد. پس از خواب/بیداری هم همچنان کار می‌کند.',
    },
    {
      title: 'کیل سوییچ (Kill Switch) که خودش را پاک‌سازی می‌کند',
      html: 'در صورت قطع پروکسی ترافیک را مسدود می‌کند — و پس از آن قوانین فایروال خود را به‌طور قابل اعتماد حذف می‌کند. یک اسکریپت بازیابی هم برای احتیاط همراه افزونه ارائه می‌شود.',
    },
    {
      title: 'پنل مدیریت وب',
      html: 'یک کد QR را از روی Deck اسکن کنید و همه‌چیز را از گوشی خود مدیریت کنید: سرورها، وارد/صادر کردن، تنظیمات، به‌روزرسانی‌ها. با توکن محافظت می‌شود، نرخ درخواست محدود است و کلید روشن/خاموش دسترسی شبکه محلی دارد.',
    },
    {
      title: 'پایدار از پایه',
      html: 'سرپرست فرایند هسته‌ای که کرش کرده را در چند ثانیه دوباره راه‌اندازی می‌کند، مسیرها پس از خواب سیستم ترمیم می‌شوند، نسخه‌ها پین شده‌اند — و همه این‌ها با ۳۸۵ تست بک‌اند پوشش داده شده‌اند.',
    },
  ],

  panel: {
    titleHtml: 'منوی دسترسی سریع برای بازی کردن است.<br>پنل برای مدیریت کردن است.',
    introHtml:
      'QAM مینیمال باقی می‌ماند: اتصال، انتخاب سرور، دیدن سرعت. برای بقیه موارد یک <b>پنل مدیریت وب با ظاهر Steam</b> وجود دارد که خود افزونه آن را از طریق HTTPS ارائه می‌دهد:',
    list: [
      'داشبورد با وضعیت زنده و نموداری از سرعت دو دقیقه اخیر',
      'فهرست سرورها بر اساس تأخیر مرتب‌شده، همراه با نشان پروتکل و هسته',
      'نوار اشتراک: به‌روزرسانی، تغییر نام، زمان‌بندی به‌روزرسانی خودکار، سهمیه و تاریخ انقضا',
      'وارد کردن هر چیزی · خروجی گرفتن از هر سرور به‌صورت لینک اشتراک‌گذاری یا یک اشتراک',
      'بررسی‌کننده به‌روزرسانی برای افزونه و هسته‌های آن — بدون هیچ تله‌متری',
      'انگلیسی و روسی، قابل تغییر در همان لحظه',
    ],
    securityHtml:
      '<b>مدل امنیتی:</b> توکن مخصوص هر نصب (جفت‌شده با QR)، مقایسه با زمان ثابت، محدودسازی نرخ تلاش‌های ناموفق برای ورود، اطلاعات ورود هرگز در نماهای فهرست نمایش داده نمی‌شود — و یک کلید در QAM برای محدود کردن کل پنل فقط به خود Deck.',
  },

  install: {
    title: 'نصب',
    prereqTitle: 'پیش‌نیازها',
    prereqHtml: [
      'یک Steam Deck با <a href="https://wiki.deckbrew.xyz/" target="_blank" rel="noopener">Decky Loader</a> نصب‌شده',
      '<span class="badge-stable">STABLE</span> نسخه‌های v2 روی سخت‌افزار واقعی تست شده و روزانه استفاده می‌شوند — اگر باز هم مشکلی دیدید، لطفاً <a href="https://github.com/VadimOnix/xray-decky/issues" target="_blank" rel="noopener">گزارش دهید</a>',
    ],
    methods: [
      {
        title: 'گزینه اول · حالت دسکتاپ (Desktop Mode)',
        stepsHtml: [
          'به حالت دسکتاپ بروید',
          'فایل <a href="https://raw.githubusercontent.com/VadimOnix/xray-decky/master/scripts/Install-Xray-Decky.desktop" target="_blank" rel="noopener">Install‑Xray‑Decky.desktop</a> را دانلود کنید',
          'Properties → Permissions → «Is executable»',
          'برای اجرای نصب‌کننده دوبار کلیک کنید',
        ],
      },
      {
        title: 'گزینه دوم · اسکریپت در Konsole',
        stepsHtml: [
          'به حالت دسکتاپ بروید و Konsole را باز کنید',
          'دستور <code>curl -sSL https://raw.githubusercontent.com/VadimOnix/xray-decky/master/scripts/install-xray-decky.sh | bash</code> را اجرا کنید',
          'اسکریپت Decky Loader را بررسی می‌کند، آخرین نسخه را دانلود و نصب می‌کند',
        ],
      },
      {
        title: 'گزینه سوم · آرشیو (zip)',
        stepsHtml: [
          'فایل zip <a href="https://github.com/VadimOnix/xray-decky/releases/latest" target="_blank" rel="noopener">آخرین نسخه منتشرشده</a> را دریافت کنید',
          'Decky → Settings → Developer → Install Plugin from URL',
          'لینک zip را پیست کنید',
        ],
      },
    ],
    noteHtml:
      'افزونهٔ Xray Decky <b>در Decky Plugin Store منتشر نمی‌شود</b> — آن را با اسکریپت نصب یا فایل zip نسخهٔ منتشرشده که در بالا آمده نصب کنید.',
    tunTitle: 'چرا حالت TUN؟',
    tunHtml:
      'در حالت گیمینگ، Steam تنظیمات سیستمی SOCKS را نادیده می‌گیرد — بازی‌ها و سرویس‌های سیستمی از کنار پروکسی رد می‌شوند. <b>TUN یک اینترفیس شبکه مجازی می‌سازد که همه‌چیز را مسیریابی می‌کند</b>، پس همان حالتی است که واقعاً می‌خواهید. فقط کلید را بزنید؛ مسیرها و پاک‌سازی آن‌ها را خود افزونه انجام می‌دهد.',
  },

  usageTitle: 'از صفر تا پروکسی‌شده در سه گام',
  usage: [
    {
      number: '1',
      title: 'وارد کردن',
      body: 'یک لینک اشتراک‌گذاری یا URL اشتراک را در QAM پیست کنید — یا کد QR را اسکن کرده و از گوشی خود پیست کنید. تمام سرورهای یک اشتراک ذخیره می‌شوند.',
    },
    {
      number: '2',
      title: 'اتصال',
      body: 'یک کلید. وضعیت و سرعت زنده درست در کارت دسترسی سریع. هر زمان که خواستید سرور دیگری انتخاب کنید — اتصال مجدد خودکار است.',
    },
    {
      number: '3',
      title: 'پوشش کل سیستم',
      body: 'برای پوشش حالت گیمینگ، حالت TUN را فعال کنید، در صورت نیاز به محافظت سخت‌گیرانه در برابر نشت، کیل سوییچ را هم اضافه کنید و بقیه را از پنل وب مدیریت کنید.',
    },
  ],

  faqTitle: 'رفع اشکال',
  faq: [
    {
      q: 'اتصال برقرار نمی‌شود',
      html: '<ul><li>مطمئن شوید لینک اشتراک‌گذاری یا URL اشتراک معتبر است — لینک‌های نامعتبر پیش از آنکه یک پیکربندی سالم را خراب کنند رد می‌شوند</li><li>اتصال شبکه Steam Deck خود را بررسی کنید</li><li>سرورهای فهرست را پینگ کنید و سریع‌ترین را امتحان کنید</li></ul>',
    },
    {
      q: 'حالت TUN کار نمی‌کند',
      html: '<ul><li>افزونهٔ Xray Decky دسترسی root را به‌صورت خودکار از طریق Decky Loader دریافت می‌کند و نیازی به پیکربندی دستی sudoers نیست</li><li>اگر پس از به‌روزرسانی SteamOS نبود دسترسی گزارش شد، Decky Loader را ری‌استارت کنید (<code>sudo systemctl restart plugin_loader</code>) و دوباره TUN را فعال کنید</li></ul>',
    },
    {
      q: 'کیل سوییچ جلوی ترافیک را گرفته است',
      html: '<ul><li>پروکسی را دوباره وصل کنید — کیل سوییچ به‌طور خودکار آزاد می‌شود</li><li>یا در افزونه/پنل مدیریت روی <b>Unblock traffic</b> بزنید</li><li>در بدترین حالت، دستور <code>sudo bash ~/homebrew/plugins/xray-decky/recover.sh</code> را اجرا کنید تا شبکه بدون قید و شرط بازیابی شود</li></ul>',
    },
    {
      q: 'پنل مدیریت از گوشی باز نمی‌شود',
      html: '<ul><li>کلید <b>Allow LAN access</b> را در تنظیمات QAM بررسی کنید — در حالت مخصوص Deck، پنل عمداً از سایر دستگاه‌ها غیرقابل‌دسترس است</li><li>هر دو دستگاه باید در یک شبکه باشند؛ هشدار گواهی خودامضا را بپذیرید</li><li>کد QR شامل توکنی مخصوص همین نصب است — با اسکن جفت شوید، URL را دستی وارد نکنید</li></ul>',
    },
    {
      q: 'باینری xray-core یافت نشد',
      html: '<ul><li>افزونه در اجرای بعدی به‌طور خودکار هسته پین‌شده خود را دوباره دانلود می‌کند</li><li>آفلاین هستید؟ از <a href="https://github.com/XTLS/Xray-core/releases" target="_blank" rel="noopener">صفحه انتشارهای Xray-core</a> دانلود کرده و فایل‌های <code>xray-core</code>، <code>geoip.dat</code> و <code>geosite.dat</code> را در <code>~/homebrew/data/xray-decky/bin/</code> (یا <code>~/homebrew/plugins/xray-decky/bin/</code>) قرار دهید</li></ul>',
    },
    {
      q: 'آیا Steam Deck از VPN پشتیبانی می‌کند؟',
      html: '<p>به‌صورت پیش‌فرض خیر — SteamOS با هیچ کلاینت VPN عرضه نمی‌شود و حالت گیمینگ تنظیمات پروکسی سیستم را نادیده می‌گیرد. Xray Decky این قابلیت را به‌صورت یک افزونه Decky Loader اضافه می‌کند: حالت TUN آن تمام ترافیک سیستم را تونل می‌کند، بنابراین در حالت گیمینگ هم کار می‌کند.</p>',
    },
    {
      q: 'چطور در حالت گیمینگ از VPN استفاده کنم؟',
      html: `<p>افزونه را نصب کنید، لینک سرور را وارد کنید، حالت TUN را فعال کرده و وصل شوید — همه این کارها از همان منوی دسترسی سریع، بدون رفتن به حالت دسکتاپ. راهنمای گام‌به‌گام را ببینید: <a href="${guideHref}">راه‌اندازی VPN روی Steam Deck</a>.</p>`,
    },
    {
      q: 'آیا Xray Decky یک VPN واقعی است یا پروکسی؟',
      html: '<p>از نظر فنی یک کلاینت پروکسی است (xray-core / sing-box) — اما با حالت TUN همان کاری را می‌کند که یک VPN انجام می‌دهد: یک اینترفیس مجازی هر بسته سیستم را از میان تونل رمزنگاری‌شده عبور می‌دهد. بدون TUN، مانند یک پروکسی SOCKS برای حالت دسکتاپ عمل می‌کند.</p>',
    },
  ],

  donate: {
    title: 'حمایت از پروژه',
    intro:
      'Xray Decky رایگان و متن‌باز است و در اوقات فراغت توسعه داده می‌شود. اگر به کارتان آمد، با یک کمک مالی رمزارزی به ادامه توسعه آن کمک کنید. همه آدرس‌های زیر متعلق به توسعه‌دهنده پروژه است.',
    copy: 'کپی',
    copied: 'کپی شد',
  },

  footer: {
    links: ['GitHub', 'تغییرات', 'نسخه‌ها', 'گزارش مشکل', 'نقشه راه', 'Decky Loader', 'Xray-core'],
    copy: 'Xray Decky · مجوز MIT · ساخته‌شده برای Steam Deck',
  },

  guide: {
    seo: {
      title: 'راه‌اندازی VPN روی Steam Deck (حالت گیمینگ) | Xray Decky',
      description:
        'گام‌به‌گام: نصب VPN روی Steam Deck با Decky Loader و Xray Decky — کارکرد در حالت گیمینگ از طریق TUN، بدون نیاز به رفتن به حالت دسکتاپ.',
    },
    h1: 'چطور VPN را روی Steam Deck راه‌اندازی کنیم (شامل حالت گیمینگ)',
    intro:
      'SteamOS هیچ کلاینت VPN داخلی ندارد و در حالت گیمینگ، بازی‌ها تنظیمات پروکسی سیستم را کاملاً نادیده می‌گیرند. این راهنما Xray Decky را راه‌اندازی می‌کند — یک افزونه رایگان و متن‌باز VPN و پروکسی برای Decky Loader — تا تمام ترافیک شما در سطح کل سیستم تونل شود، بدون آنکه لازم باشد حالت گیمینگ را ترک کنید.',
    whyTun: {
      title: 'چرا به TUN نیاز دارید، نه فقط یک پروکسی',
      body: 'Steam در حالت گیمینگ تنظیمات پروکسی SOCKS را نادیده می‌گیرد. حالت TUN یک اینترفیس شبکه مجازی می‌سازد که تمام ترافیک سیستم — بازی‌ها، به‌روزرسانی‌ها، چت صوتی — را می‌گیرد و از طریق اتصال رمزنگاری‌شده شما به سرور مسیریابی می‌کند. همین موضوع باعث می‌شود مانند یک VPN رفتار کند، نه یک پروکسی SOCKS که بازی‌ها به‌سادگی آن را نادیده می‌گیرند.',
    },
    prereqTitle: 'چه چیزی لازم دارید',
    prereqHtml: [
      'یک Steam Deck (هر مدلی)',
      '<a href="https://wiki.deckbrew.xyz/" target="_blank" rel="noopener">Decky Loader</a> نصب‌شده',
      'یک لینک اشتراک‌گذاری سرور یا اشتراک — <code>vless://</code>، <code>vmess://</code>، <code>trojan://</code>، <code>ss://</code>، <code>socks://</code>، <code>hysteria2://</code>، <code>tuic://</code> یا یک URL اشتراک',
    ],
    stepsTitle: 'پنج گام تا یک VPN کارآمد',
    stepsHtml: [
      '<b>نصب Decky Loader</b> — طبق <a href="https://wiki.deckbrew.xyz/" target="_blank" rel="noopener">ویکی deckbrew.xyz</a> عمل کنید؛ اگر از قبل نصب دارید این مرحله را رد کنید.',
      '<b>نصب Xray Decky</b> — در حالت دسکتاپ اسکریپت نصب را اجرا کنید (<code>curl -sSL https://raw.githubusercontent.com/VadimOnix/xray-decky/master/scripts/install-xray-decky.sh | bash</code>)، یا فایل zip نسخهٔ منتشرشده را از مسیر Decky → Settings → Developer → Install Plugin from URL نصب کنید. این افزونه در Decky Plugin Store نیست.',
      '<b>وارد کردن سرور</b> — کارت افزونه را در Quick Access باز کنید و لینک اشتراک‌گذاری یا URL اشتراک را پیست کنید؛ یا کد QR را اسکن کرده و از گوشی خود پیست کنید.',
      '<b>فعال‌سازی حالت TUN</b> — فقط یک کلید در تنظیمات افزونه؛ مسیرها و پاک‌سازی آن‌ها خودکار است. در صورت تمایل، برای محافظت سخت‌گیرانه در برابر نشت، کیل سوییچ را هم فعال کنید.',
      '<b>اتصال و تأیید</b> — کلید اتصال را بزنید و سرعت زنده را در کارت تماشا کنید؛ یک صفحه فروشگاه با محدودیت جغرافیایی یا یک سایت نمایش IP را در مرورگر Deck باز کنید تا از IP خروجی جدید مطمئن شوید.',
    ],
    troubleshootingTitle: 'چیزی درست کار نمی‌کند؟',
    troubleshootingHtml: `به <a href="${landingFaqHref}">FAQ رفع اشکال</a> در صفحه اصلی سر بزنید — شکست اتصال، حالت TUN، کیل سوییچ و دسترسی به پنل مدیریت را پوشش می‌دهد. در بدترین حالت، دستور <code>sudo bash ~/homebrew/plugins/xray-decky/recover.sh</code> را اجرا کنید تا شبکه بدون قید و شرط بازیابی شود.`,
  },
} satisfies Dict;
