from dataclasses import dataclass


@dataclass(frozen=True)
class SectorETF:
    code: str
    name: str
    holdings: tuple[tuple[str, str], ...]  # (code, name)


CN_BENCHMARKS: tuple[tuple[str, str], ...] = (
    ("510300", "沪深300ETF"),
    ("510500", "中证500ETF"),
    ("512100", "中证1000ETF"),
    ("159915", "创业板ETF"),
)

CN_SECTORS: tuple[SectorETF, ...] = (
    SectorETF("512480", "半导体ETF", (
        ("688981", "中芯国际"), ("002371", "北方华创"), ("688041", "海光信息"), ("688256", "寒武纪"),
        ("603501", "韦尔股份"), ("688012", "中微公司"), ("688008", "澜起科技"), ("603986", "兆易创新"),
    )),
    SectorETF("515880", "通信ETF", (
        ("300308", "中际旭创"), ("300502", "新易盛"), ("000063", "中兴通讯"), ("601138", "工业富联"),
        ("300394", "天孚通信"), ("600522", "中天科技"), ("600487", "亨通光电"), ("300628", "亿联网络"),
    )),
    SectorETF("512720", "计算机ETF", (
        ("002230", "科大讯飞"), ("688111", "金山办公"), ("300033", "同花顺"), ("600570", "恒生电子"),
        ("603019", "中科曙光"), ("000977", "浪潮信息"), ("000938", "紫光股份"), ("600845", "宝信软件"),
    )),
    SectorETF("159732", "消费电子ETF", (
        ("002475", "立讯精密"), ("000725", "京东方A"), ("688036", "传音控股"), ("002241", "歌尔股份"),
        ("300433", "蓝思科技"), ("002938", "鹏鼎控股"), ("002384", "东山精密"), ("002600", "领益智造"),
    )),
    SectorETF("516010", "游戏传媒ETF", (
        ("002027", "分众传媒"), ("300418", "昆仑万维"), ("002555", "三七互娱"), ("002602", "世纪华通"),
        ("002517", "恺英网络"), ("300002", "神州泰岳"), ("300251", "光线传媒"), ("300413", "芒果超媒"),
    )),
    SectorETF("515790", "光伏ETF", (
        ("300274", "阳光电源"), ("601012", "隆基绿能"), ("002129", "TCL中环"), ("600438", "通威股份"),
        ("688223", "晶科能源"), ("688599", "天合光能"), ("002459", "晶澳科技"), ("605117", "德业股份"),
    )),
    SectorETF("159755", "电池ETF", (
        ("300750", "宁德时代"), ("002594", "比亚迪"), ("300014", "亿纬锂能"), ("002050", "三花智控"),
        ("002460", "赣锋锂业"), ("002709", "天赐材料"), ("002340", "格林美"), ("603659", "璞泰来"),
    )),
    SectorETF("516110", "汽车ETF", (
        ("002594", "比亚迪"), ("601127", "赛力斯"), ("601633", "长城汽车"), ("000625", "长安汽车"),
        ("600104", "上汽集团"), ("600660", "福耀玻璃"), ("601689", "拓普集团"), ("002920", "德赛西威"),
    )),
    SectorETF("562500", "机器人ETF", (
        ("300124", "汇川技术"), ("688169", "石头科技"), ("002236", "大华股份"), ("688777", "中控技术"),
        ("688017", "绿的谐波"), ("002472", "双环传动"), ("002747", "埃斯顿"), ("300024", "机器人"),
    )),
    SectorETF("512660", "军工ETF", (
        ("600150", "中国船舶"), ("600760", "中航沈飞"), ("600893", "航发动力"), ("002179", "中航光电"),
        ("000768", "中航西飞"), ("600862", "中航高科"), ("300699", "光威复材"), ("600372", "中航机载"),
    )),
    SectorETF("512010", "医药ETF", (
        ("600276", "恒瑞医药"), ("300760", "迈瑞医疗"), ("603259", "药明康德"), ("600436", "片仔癀"),
        ("300015", "爱尔眼科"), ("688271", "联影医疗"), ("002422", "科伦药业"), ("688235", "百济神州"),
    )),
    SectorETF("560080", "中药ETF", (
        ("000538", "云南白药"), ("600436", "片仔癀"), ("000423", "东阿阿胶"), ("600085", "同仁堂"),
        ("000999", "华润三九"), ("600332", "白云山"), ("002603", "以岭药业"), ("600566", "济川药业"),
    )),
    SectorETF("512400", "有色金属ETF", (
        ("601899", "紫金矿业"), ("601600", "中国铝业"), ("603993", "洛阳钼业"), ("600547", "山东黄金"),
        ("600111", "北方稀土"), ("600489", "中金黄金"), ("603799", "华友钴业"), ("000807", "云铝股份"),
    )),
    SectorETF("515220", "煤炭ETF", (
        ("601088", "中国神华"), ("601225", "陕西煤业"), ("600188", "兖矿能源"), ("601898", "中煤能源"),
        ("000983", "山西焦煤"), ("601699", "潞安环能"), ("600985", "淮北矿业"), ("601666", "平煤股份"),
    )),
    SectorETF("159870", "化工ETF", (
        ("600309", "万华化学"), ("000792", "盐湖股份"), ("600989", "宝丰能源"), ("600160", "巨化股份"),
        ("600426", "华鲁恒升"), ("002493", "荣盛石化"), ("600346", "恒力石化"), ("002601", "龙佰集团"),
    )),
    SectorETF("159611", "电力ETF", (
        ("600900", "长江电力"), ("601985", "中国核电"), ("600905", "三峡能源"), ("600886", "国投电力"),
        ("600795", "国电电力"), ("600011", "华能国际"), ("600674", "川投能源"), ("003816", "中国广核"),
    )),
    SectorETF("512880", "证券ETF", (
        ("600030", "中信证券"), ("300059", "东方财富"), ("601688", "华泰证券"), ("601211", "国泰君安"),
        ("600999", "招商证券"), ("000776", "广发证券"), ("601995", "中金公司"), ("601066", "中信建投"),
    )),
    SectorETF("512800", "银行ETF", (
        ("600036", "招商银行"), ("601166", "兴业银行"), ("601398", "工商银行"), ("601328", "交通银行"),
        ("601288", "农业银行"), ("600919", "江苏银行"), ("002142", "宁波银行"), ("000001", "平安银行"),
    )),
    SectorETF("512890", "红利低波ETF", (
        ("601088", "中国神华"), ("601225", "陕西煤业"), ("601328", "交通银行"), ("601288", "农业银行"),
        ("601006", "大秦铁路"), ("600019", "宝钢股份"), ("600028", "中国石化"), ("600585", "海螺水泥"),
    )),
    SectorETF("515170", "食品饮料ETF", (
        ("600519", "贵州茅台"), ("000858", "五粮液"), ("600887", "伊利股份"), ("000568", "泸州老窖"),
        ("600809", "山西汾酒"), ("603288", "海天味业"), ("002304", "洋河股份"), ("605499", "东鹏饮料"),
    )),
    SectorETF("159996", "家电ETF", (
        ("000333", "美的集团"), ("000651", "格力电器"), ("600690", "海尔智家"), ("002050", "三花智控"),
        ("688169", "石头科技"), ("600060", "海信视像"), ("000921", "海信家电"), ("002032", "苏泊尔"),
    )),
    SectorETF("516970", "基建50ETF", (
        ("601668", "中国建筑"), ("601390", "中国中铁"), ("601186", "中国铁建"), ("601800", "中国交建"),
        ("601669", "中国电建"), ("601618", "中国中冶"), ("601117", "中国化学"), ("600039", "四川路桥"),
    )),
    SectorETF("512200", "房地产ETF", (
        ("600048", "保利发展"), ("000002", "万科A"), ("001979", "招商蛇口"), ("600515", "海南机场"),
        ("600895", "张江高科"), ("002244", "滨江集团"), ("600325", "华发股份"), ("601155", "新城控股"),
    )),
    SectorETF("159662", "交运ETF", (
        ("601919", "中远海控"), ("601816", "京沪高铁"), ("002352", "顺丰控股"), ("601006", "大秦铁路"),
        ("600009", "上海机场"), ("600115", "中国东航"), ("600029", "南方航空"), ("601872", "招商轮船"),
    )),
)

US_BENCHMARKS: tuple[tuple[str, str], ...] = (
    ("SPY", "S&P 500 ETF"),
    ("QQQ", "Nasdaq 100 ETF"),
    ("IWM", "Russell 2000 ETF"),
)

US_SECTORS: tuple[SectorETF, ...] = (
    SectorETF("XLK", "Technology", (
        ("AAPL", "Apple"), ("MSFT", "Microsoft"), ("NVDA", "NVIDIA"), ("AVGO", "Broadcom"),
        ("ORCL", "Oracle"), ("CRM", "Salesforce"), ("CSCO", "Cisco"), ("ADBE", "Adobe"),
    )),
    SectorETF("SOXX", "Semiconductors", (
        ("NVDA", "NVIDIA"), ("AVGO", "Broadcom"), ("AMD", "AMD"), ("QCOM", "Qualcomm"),
        ("TXN", "Texas Instruments"), ("AMAT", "Applied Materials"), ("MU", "Micron"), ("LRCX", "Lam Research"),
    )),
    SectorETF("IGV", "Software", (
        ("MSFT", "Microsoft"), ("ORCL", "Oracle"), ("CRM", "Salesforce"), ("NOW", "ServiceNow"),
        ("ADBE", "Adobe"), ("INTU", "Intuit"), ("PANW", "Palo Alto"), ("CRWD", "CrowdStrike"),
    )),
    SectorETF("XLC", "Communication", (
        ("META", "Meta"), ("GOOGL", "Alphabet"), ("NFLX", "Netflix"), ("TMUS", "T-Mobile"),
        ("DIS", "Disney"), ("VZ", "Verizon"), ("T", "AT&T"), ("CMCSA", "Comcast"),
    )),
    SectorETF("XLY", "Consumer Discretionary", (
        ("AMZN", "Amazon"), ("TSLA", "Tesla"), ("HD", "Home Depot"), ("MCD", "McDonald's"),
        ("BKNG", "Booking"), ("LOW", "Lowe's"), ("TJX", "TJX"), ("SBUX", "Starbucks"),
    )),
    SectorETF("XLP", "Consumer Staples", (
        ("COST", "Costco"), ("PG", "Procter & Gamble"), ("WMT", "Walmart"), ("KO", "Coca-Cola"),
        ("PEP", "PepsiCo"), ("PM", "Philip Morris"), ("MDLZ", "Mondelez"), ("CL", "Colgate"),
    )),
    SectorETF("XLF", "Financials", (
        ("BRK-B", "Berkshire"), ("JPM", "JPMorgan"), ("V", "Visa"), ("MA", "Mastercard"),
        ("BAC", "Bank of America"), ("WFC", "Wells Fargo"), ("GS", "Goldman Sachs"), ("MS", "Morgan Stanley"),
    )),
    SectorETF("XLV", "Health Care", (
        ("LLY", "Eli Lilly"), ("UNH", "UnitedHealth"), ("JNJ", "J&J"), ("ABBV", "AbbVie"),
        ("MRK", "Merck"), ("TMO", "Thermo Fisher"), ("ABT", "Abbott"), ("ISRG", "Intuitive Surgical"),
    )),
    SectorETF("XBI", "Biotech", (
        ("VRTX", "Vertex"), ("REGN", "Regeneron"), ("GILD", "Gilead"), ("AMGN", "Amgen"),
        ("BIIB", "Biogen"), ("MRNA", "Moderna"), ("ALNY", "Alnylam"), ("EXEL", "Exelixis"),
    )),
    SectorETF("XLI", "Industrials", (
        ("GE", "GE Aerospace"), ("CAT", "Caterpillar"), ("RTX", "RTX"), ("UBER", "Uber"),
        ("HON", "Honeywell"), ("UNP", "Union Pacific"), ("ETN", "Eaton"), ("DE", "Deere"),
    )),
    SectorETF("ITA", "Aerospace & Defense", (
        ("GE", "GE Aerospace"), ("RTX", "RTX"), ("LMT", "Lockheed Martin"), ("BA", "Boeing"),
        ("NOC", "Northrop Grumman"), ("GD", "General Dynamics"), ("LHX", "L3Harris"), ("AXON", "Axon"),
    )),
    SectorETF("XLE", "Energy", (
        ("XOM", "ExxonMobil"), ("CVX", "Chevron"), ("COP", "ConocoPhillips"), ("EOG", "EOG Resources"),
        ("WMB", "Williams"), ("SLB", "Schlumberger"), ("MPC", "Marathon"), ("PSX", "Phillips 66"),
    )),
    SectorETF("XLB", "Materials", (
        ("LIN", "Linde"), ("SHW", "Sherwin-Williams"), ("FCX", "Freeport-McMoRan"), ("NEM", "Newmont"),
        ("ECL", "Ecolab"), ("APD", "Air Products"), ("NUE", "Nucor"), ("DOW", "Dow"),
    )),
    SectorETF("GDX", "Gold Miners", (
        ("NEM", "Newmont"), ("AEM", "Agnico Eagle"), ("WPM", "Wheaton Precious"), ("FNV", "Franco-Nevada"),
        ("KGC", "Kinross Gold"), ("AU", "AngloGold"), ("RGLD", "Royal Gold"), ("AGI", "Alamos Gold"),
    )),
    SectorETF("XLU", "Utilities", (
        ("NEE", "NextEra"), ("SO", "Southern Co"), ("DUK", "Duke Energy"), ("CEG", "Constellation"),
        ("SRE", "Sempra"), ("AEP", "American Electric"), ("VST", "Vistra"), ("D", "Dominion"),
    )),
    SectorETF("XLRE", "Real Estate", (
        ("PLD", "Prologis"), ("AMT", "American Tower"), ("EQIX", "Equinix"), ("WELL", "Welltower"),
        ("SPG", "Simon Property"), ("DLR", "Digital Realty"), ("PSA", "Public Storage"), ("O", "Realty Income"),
    )),
)
