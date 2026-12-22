"""HOI4 régiónevek magyarul. Ami nincs benne, az eredeti néven marad (pl. Lancashire, Kansai).
A betöltő (data/hoi4_importer.py) és a tools/regio_nevek.py használja."""

REGIO_HU = {
    # --- Magyarország és szomszédai ---
    "North Transdanubia": "Észak-Dunántúl", "South Transdanubia": "Dél-Dunántúl", "Northern Hungary": "Észak-Magyarország",
    "Tiszántúl": "Tiszántúl", "Bács-Kiskun": "Bács-Kiskun", "Backa": "Bácska", "Banat": "Bánság", "West Banat": "Nyugat-Bánság",
    "Transylvania": "Erdély", "North Transylvania": "Észak-Erdély", "Crisana": "Körösvidék", "Burgenland": "Őrvidék",
    "Southern Slovakia": "Dél-Szlovákia", "Eastern Slovakia": "Kelet-Szlovákia", "Western Slovakia": "Nyugat-Szlovákia",
    "Podkarpatská Rus": "Kárpátalja", "Bucovina": "Bukovina", "Bessarabia": "Besszarábia", "Southern Bessarabia": "Dél-Besszarábia",
    "Muntenia": "Havasalföld", "Oltenia": "Olténia", "Dobrudja": "Dobrudzsa", "Northern Dobruja": "Észak-Dobrudzsa",
    "Moldova": "Moldva", "Croatia": "Horvátország", "Dalmatia": "Dalmácia", "Bosnia": "Bosznia", "Herzegovina": "Hercegovina",
    "Serbia": "Szerbia", "Southern Serbia": "Dél-Szerbia", "Montenegro": "Montenegró", "Macedonia": "Macedónia",
    "Central Macedonia": "Közép-Macedónia", "Kosovo": "Koszovó", "Morava": "Morava-vidék", "Ljubljana": "Ljubljana",
    "North Slovenia": "Észak-Szlovénia", "Istria": "Isztria", "Litorale": "Tengermellék", "Zara": "Zára",
    "Niederösterreich": "Alsó-Ausztria", "Oberösterreich": "Felső-Ausztria", "Steiermark-Kärnten": "Stájerország és Karintia",
    "Tirol": "Tirol", "Vorarlberg": "Vorarlberg", "Ostmark": "Ostmark",
    "Bohemia": "Csehország", "Moravia": "Morvaország", "Ceské Slezsko": "Cseh-Szilézia", "Tešínsko": "Teschen-vidék",
    "North Sudetenland": "Észak-Szudétavidék", "South Sudetenland": "Dél-Szudétavidék",
    # --- Lengyelország, Baltikum ---
    "Warszawa": "Varsó", "Kraków": "Krakkó", "Łódz": "Łódź", "Poznań": "Poznań", "Lwów": "Lemberg", "Wilno": "Vilna",
    "Wołyn": "Volhínia", "Polesie": "Polézia", "Stanisławów": "Sztanyiszlav", "Danzig": "Danzig", "Königsberg": "Königsberg",
    "Ermland-Masuren": "Varmia és Mazúria", "Oberschlesien": "Felső-Szilézia", "Niederschlesien": "Alsó-Szilézia",
    "Hinterpommern": "Hátsó-Pomeránia", "Vorpommern": "Elő-Pomeránia", "Rīga": "Riga", "Kurzeme": "Kurland",
    "Vidzeme": "Livónia", "Latgale": "Latgale", "Zemgale": "Zemgale", "Klaipeda": "Memel-vidék",
    "Žemaitija": "Szamogitia", "Aukštaitija": "Aukštaitija", "Sūduva": "Sūduva", "Harju": "Harju", "Saaremaa": "Ösel",
    # --- Németország ---
    "Oberbayern": "Felső-Bajorország", "Niederbayern": "Alsó-Bajorország", "Franken": "Frankföld", "Sachsen": "Szászország",
    "Thüringen": "Türingia", "Hessen": "Hessen", "Westfalen": "Vesztfália", "Rhineland": "Rajna-vidék",
    "Württemberg": "Württemberg", "Baden": "Baden", "Mecklenburg": "Mecklenburg", "Brandenburg": "Brandenburg",
    "Schleswig": "Schleswig", "Holstein": "Holstein", "Hannover": "Hannover", "Moselland": "Mosel-vidék",
    # --- Nyugat-Európa ---
    "Ile de France": "Île-de-France", "Normandy": "Normandia", "Brittany": "Bretagne", "Picardy": "Pikárdia",
    "Champagne": "Champagne", "Bourgogne": "Burgundia", "Franche-Comte": "Franche-Comté", "Alsace-Lorraine": "Elzász-Lotaringia",
    "Aquitaine": "Aquitánia", "Languedoc": "Languedoc", "Midi Pyrenees": "Midi-Pyrénées", "Savoy": "Savoya",
    "Corsica": "Korzika", "Alpes": "Alpok", "Rhone": "Rhône-vidék", "Centre": "Centre", "Loire": "Loire-vidék",
    "Vlaanderen": "Flandria", "Wallonie": "Vallónia", "Holland": "Hollandia", "Brabant": "Brabant", "Friesland": "Frízföld",
    "Luxembourg": "Luxemburg", "Swiss Plateau": "Svájci-fennsík", "Western Swiss Alps": "Nyugati Svájci-Alpok",
    "Eastern Swiss Alps": "Keleti Svájci-Alpok", "Jura Mountains": "Jura-hegység", "Ticino": "Ticino",
    "Greater London Area": "London és környéke", "East Anglia": "Kelet-Anglia", "East Midlands": "Kelet-Midlands",
    "West Midlands": "Nyugat-Midlands", "South-West England": "Délnyugat-Anglia", "Scottish Highlands": "Skót-felföld",
    "Wales": "Wales", "Northern Ireland": "Észak-Írország", "Shetland Islands": "Shetland-szigetek", "Isle of Man": "Man-sziget",
    "Faroe Islands": "Feröer", "Iceland": "Izland", "Greenland": "Grönland",
    "Cataluña": "Katalónia", "País Vasco": "Baszkföld", "Andalucia": "Andalúzia", "Sevilla": "Sevilla",
    "Islas Baleares": "Baleár-szigetek", "Islas Canarias": "Kanári-szigetek", "Eastern Aragón": "Kelet-Aragónia",
    "Western Aragón": "Nyugat-Aragónia", "Lisbon": "Lisszabon", "Azores": "Azori-szigetek",
    # --- Olaszország, Balkán déli része ---
    "Piemonte": "Piemont", "Lombardia": "Lombardia", "Toscana": "Toszkána", "Lazio": "Lazio", "Campania": "Campania",
    "Puglia": "Apulia", "Calabria": "Calabria", "Sicilia": "Szicília", "Sardegna": "Szardínia", "Veneto": "Velence-vidék",
    "Emilia Romagna": "Emilia-Romagna", "Alto Adige": "Dél-Tirol", "Trentino": "Trentino", "Abruzzo": "Abruzzo",
    "Malta": "Málta", "Dodecaneso": "Dodekanészosz", "Aegean Islands": "Égei-szigetek", "Crete": "Kréta",
    "Attica": "Attika", "Peloponnese": "Peloponnészosz", "Epirus": "Épeirosz", "Northern Epirus": "Észak-Épeirosz",
    "Thrace": "Trákia", "Central Albania": "Közép-Albánia", "Shkodër": "Shkodra", "Sofia": "Szófia", "Moesia": "Mőszia",
    "Cyprus": "Ciprus", "Istanbul": "Isztambul", "Edirne": "Drinápoly",
    # --- Skandinávia ---
    "Jylland": "Jütland", "Sønderjylland": "Dél-Jütland", "Sjaelland": "Sjælland", "Fyn": "Fünen", "Skåne": "Skåne",
    "Åland": "Åland", "Karjala": "Karélia", "Lappi": "Lappföld", "Uusimaa": "Uusimaa",
    # --- Szovjet területek ---
    "Moscow": "Moszkva", "Leningrad": "Leningrád", "Kiev": "Kijev", "Kharkov": "Harkov", "Odessa": "Odessza",
    "Crimea": "Krím", "Abkhazia": "Abházia", "Armenia": "Örményország", "Azerbaijan": "Azerbajdzsán",
    "Georgia": "Grúzia", "Chechnya-Ingushetia": "Csecsenföld és Ingusföld", "North Ossetia": "Észak-Oszétia",
    "Dagestan": "Dagesztán", "Kalmykia": "Kalmükföld", "Kabardino-Balkaria": "Kabard- és Balkárföld",
    "Chuvashia": "Csuvasföld", "Udmurtia": "Udmurtföld", "Buryatia": "Burjátföld", "Khakassia": "Hakaszföld",
    "Tannu Tuva": "Tuva", "Kamchatka": "Kamcsatka", "Chukotka": "Csukotka", "Chukchi Peninsula": "Csukcs-félsziget",
    "Kuril Islands": "Kuril-szigetek", "North Sakhalin": "Észak-Szahalin", "Karafuto": "Dél-Szahalin",
    "Northern Urals": "Észak-Urál", "Yakutsk": "Jakutszk", "Vladivostok": "Vlagyivosztok", "Stalingrad": "Sztálingrád",
    "Tashkent": "Taskent", "Bukhara": "Buhara", "Khiva": "Hiva", "Pamir": "Pamír",
    # --- Közel-Kelet, Afrika ---
    "Palestine": "Palesztina", "Lebanon": "Libanon", "Jordan": "Jordánia", "Damascus": "Damaszkusz", "Aleppo": "Aleppó",
    "Baghdad": "Bagdad", "Kurdistan": "Kurdisztán", "Mosul": "Moszul", "Tehran": "Teherán", "Khorasan": "Horászán",
    "North Khorasan": "Észak-Horászán", "South Khorasan": "Dél-Horászán", "East Azerbaijan": "Kelet-Azerbajdzsán",
    "West Azerbaijan": "Nyugat-Azerbajdzsán", "North Yemen": "Észak-Jemen", "South Yemen": "Dél-Jemen",
    "Province of Aden": "Áden", "Madinah": "Medina", "Rub al Khali": "Rub el-Háli", "Sinai": "Sínai-félsziget",
    "Cairo": "Kairó", "Alexandria": "Alexandria", "Suez": "Szuez", "Eastern Desert": "Keleti-sivatag",
    "Western Desert": "Nyugati-sivatag", "Libyan Desert": "Líbiai-sivatag", "Algerian Desert": "Algériai-Szahara",
    "Mauritanian Desert": "Mauritániai-sivatag", "Southern Sahara": "Dél-Szahara", "Tripolitania": "Tripolitánia",
    "Cyrenaica": "Kürenaika", "Algiers": "Algír", "Tunisia": "Tunézia", "Casablanca": "Casablanca", "Marrakech": "Marrákes",
    "Blue Nile": "Kék-Nílus", "Upper Nile": "Felső-Nílus", "North Darfur": "Észak-Dárfúr", "South Darfur": "Dél-Dárfúr",
    "Eritrea": "Eritrea", "British Somaliland": "Brit Szomáliföld", "French Somaliland": "Francia Szomáliföld",
    "Ivory Coast": "Elefántcsontpart", "Upper Volta": "Felső-Volta", "Middle Congo": "Közép-Kongó",
    "Equatorial Africa": "Egyenlítői Afrika", "Equatorial Guinea": "Egyenlítői-Guinea", "Portuguese Guinea": "Portugál Guinea",
    "Spanish Africa": "Spanyol Afrika", "Cape": "Fokföld", "Cape Verde": "Zöld-foki-szigetek", "Northeast Rhodesia": "Északkelet-Rodézia",
    "Rhodesia": "Rodézia", "South West Angola": "Délnyugat-Angola", "Madagascar": "Madagaszkár", "Saint Helena": "Szent Ilona",
    "Comoro Islands": "Comore-szigetek", "Seychelles": "Seychelle-szigetek", "Mauritius": "Mauritius",
    # --- Ázsia ---
    "Beiping": "Peiping", "East Hebei": "Kelet-Hopej", "Hebei": "Hopej", "Shandong": "Santung", "Shanxi": "Sanhszi",
    "Manchuria": "Mandzsúria", "Taiwan": "Tajvan", "Formosa": "Formosa", "Hong Kong": "Hongkong", "Macau": "Makaó",
    "Tibet": "Tibet", "Dzungaria": "Dzsungária", "Taklamakan": "Takla-Makán", "Gobi": "Góbi", "Kunlun Shan": "Kunlun",
    "Hokkaido": "Hokkaidó", "Kanto": "Kantó", "Kansai": "Kanszai", "Shikoku": "Sikoku", "Okinawa": "Okinava",
    "Kita-Tohoku": "Észak-Tóhoku", "Minami Tohoku": "Dél-Tóhoku", "Minami Kyūshū": "Dél-Kjúsú", "Kitakyūshū": "Észak-Kjúsú",
    "Iwo Jima": "Ivo Dzsima", "Kashmir": "Kasmír", "Northern Kashmir": "Észak-Kasmír", "East Bengal": "Kelet-Bengál",
    "West Bengal": "Nyugat-Bengál", "East Punjab": "Kelet-Pandzsáb", "West Punjab": "Nyugat-Pandzsáb",
    "Central India": "Közép-India", "Central Provinces": "Középső tartományok", "United Provinces": "Egyesült tartományok",
    "Northern Madras": "Észak-Madrász", "Southern Madras": "Dél-Madrász", "Madras States": "Madrászi fejedelemségek",
    "Bombay": "Bombay", "Ceylon": "Ceylon", "North Baluchistan": "Észak-Beludzsisztán", "South Baluchistan": "Dél-Beludzsisztán",
    "Khyber Pass": "Hájbar-hágó", "Central Siam": "Közép-Sziám", "Eastern Siam": "Kelet-Sziám", "Western Siam": "Nyugat-Sziám",
    "Southern Siam": "Dél-Sziám", "North Annam": "Észak-Annam", "South Annam": "Dél-Annam", "Cambodia": "Kambodzsa",
    "Cochinchine": "Kokinkína", "Tonkin": "Tonkin", "East Java": "Kelet-Jáva", "West Java": "Nyugat-Jáva",
    "South Sumatra": "Dél-Szumátra", "East Kalimantan": "Kelet-Kalimantan", "Interior Borneo": "Belső-Borneó",
    "Interior Papua": "Belső-Pápua", "The Moluccas": "Maluku-szigetek", "East Nusa Tenggara": "Kelet-Kis-Szunda-szigetek",
    "West Nusa Tenggara": "Nyugat-Kis-Szunda-szigetek", "Dutch New Guinea": "Holland Új-Guinea", "Dutch Timor": "Holland Timor",
    "Portuguese Timor": "Portugál Timor", "New Guinea": "Új-Guinea", "Northern Mindanao": "Észak-Mindanao",
    "Eastern Visayas": "Kelet-Visayas", "Western Visayas": "Nyugat-Visayas", "Singapore": "Szingapúr",
    # --- Óceánia ---
    "Western Australia": "Nyugat-Ausztrália", "South Australia": "Dél-Ausztrália", "Central Australia": "Közép-Ausztrália",
    "Central Western Australia": "Nyugat-Ausztrália belső vidéke", "North West Australia": "Északnyugat-Ausztrália",
    "South West Australia": "Délnyugat-Ausztrália", "Northern Territory": "Északi terület", "North Queensland": "Észak-Queensland",
    "West Queensland": "Nyugat-Queensland", "South West Queensland": "Délnyugat-Queensland", "New South Wales": "Új-Dél-Wales",
    "Tasmania": "Tasmánia", "Caroline Islands": "Karolina-szigetek", "Marshall Islands": "Marshall-szigetek",
    "Solomon Islands": "Salamon-szigetek", "Gilbert Islands": "Gilbert-szigetek", "Ellice Islands": "Ellice-szigetek",
    "Line Islands": "Line-szigetek", "Cocos Islands": "Kókusz-szigetek", "Aru Islands": "Aru-szigetek",
    "Santa Cruz Islands": "Santa Cruz-szigetek", "Central Islands": "Középső szigetek", "New Caledonia": "Új-Kaledónia",
    "New Hebrides": "Új-Hebridák", "Christmas Island": "Karácsony-sziget", "Easter Island": "Húsvét-sziget",
    "Midway Island": "Midway", "Wake Island": "Wake-sziget", "Attu Island": "Attu-sziget", "Phoenix Island": "Phoenix-sziget",
    "Pitcairn Island": "Pitcairn-sziget", "American Samoa": "Amerikai Szamoa", "Samoa": "Szamoa", "Fiji": "Fidzsi",
    # --- Amerika ---
    "North Carolina": "Észak-Karolina", "South Carolina": "Dél-Karolina", "North Dakota": "Észak-Dakota",
    "South Dakota": "Dél-Dakota", "West Virginia": "Nyugat-Virginia", "New England": "Új-Anglia", "New Mexico": "Új-Mexikó",
    "California": "Kalifornia", "Alaska": "Alaszka", "Pennsylvania": "Pennsylvania", "British Columbia": "Brit Columbia",
    "Northern Ontario": "Észak-Ontario", "Southern Ontario": "Dél-Ontario", "Districts of Ontario": "Ontario kerületei",
    "Northern Manitoba": "Észak-Manitoba", "N. Saskatchewan": "Észak-Saskatchewan", "N.W Territories": "Északnyugati területek",
    "Yukon Territory": "Yukon", "Nord du Quebec": "Észak-Québec", "Ouest du Quebec": "Nyugat-Québec",
    "Vancouver Island": "Vancouver-sziget", "Newfoundland": "Új-Fundland", "Nova Scotia": "Új-Skócia",
    "Mexico City": "Mexikóváros", "Yucatan": "Yucatán", "Northern Bahamas": "Észak-Bahama", "Southern Bahamas": "Dél-Bahama",
    "French Caribbean": "Francia Antillák", "Leeward Islands": "Szél alatti szigetek", "Windward Islands": "Szél felőli szigetek",
    "British Guyana": "Brit Guyana", "French Guiana": "Francia Guyana", "British Honduras": "Brit Honduras",
    "Dominican Republic": "Dominikai Köztársaság", "Panamá Canal": "Panama-csatorna", "Amazon": "Amazónia",
    "Galapagos Islands": "Galápagos-szigetek", "Falkland Islands": "Falkland-szigetek", "South Georgia": "Déli-Georgia",
    "Tierra del Fuego": "Tűzföld", "Región Mesopotámica": "Mezopotámiai régió",
}

# A már magyarított adatbázisban maradt angol átírások és az 1921-ben még nem létező nevek
# (pl. Leningrád, Sztálingrád): ezek az akkori magyar névre cserélődnek.
REGIO_1921 = {
    # --- Szovjet-Oroszország: 1921-es nevek ---
    "Leningrád": "Petrográd", "Sztálingrád": "Caricin", "Gorky": "Nyizsnyij Novgorod", "Kalinin": "Tver",
    "Kuybyshev": "Szamara", "Sverdlovsk": "Jekatyerinburg", "Kirov": "Vjatka", "Ulyanovsky": "Szimbirszk",
    "Engels-Marxstadt": "Marxstadt", "Ivanovo": "Ivanovo-Voznyeszenszk", "Novosibirsk": "Novonyikolajevszk",
    "Salekhard": "Obdorszk", "Syktyvkar": "Uszty-Sziszolszk", "Magnitogorsk": "Verhnyeuralszk",
    "Akhtubinsk": "Vlagyimirovka", "Volgodonsk": "Cimljanszkaja", "Udachny": "Viljuj", "Oyrot Region": "Hegyi-Altaj",
    "Kyzyl Orda": "Ak-Mecset", "Navoi": "Kermine", "Ashkhabad": "Poltorack", "Ayaguz": "Szergiopol",
    "Stalinabad": "Dusanbe",
    # --- Szovjet-Oroszország: magyar átírás ---
    "Akmolinsk": "Akmolinszk", "Altai Krai": "Altaj", "Arkhangelsk": "Arhangelszk", "Astrakhan": "Asztrahány",
    "Balakovo": "Balakovo", "Bodaybo": "Bodajbo", "Bratsk": "Bratszk", "Bryansk": "Brjanszk",
    "Chelyabinsk": "Cseljabinszk", "Dudinka": "Dugyinka", "Gomel": "Homel", "Guryev": "Gurjev",
    "Irkutsk": "Irkutszk", "Karagandy": "Karaganda", "Karakalpakstan": "Karakalpakföld", "Kazan": "Kazany",
    "Khatangsky": "Hatanga", "Kirensk": "Kirenszk", "Kostanay": "Kusztanaj", "Krasnodar": "Krasznodar",
    "Krasnoyarsk": "Krasznojarszk", "Kursk": "Kurszk", "Lipetsk": "Lipeck", "Mari El": "Mariföld",
    "Mikhaylovka": "Mihajlovka", "Murmansk": "Murmanszk", "Nenets": "Nyenyecföld", "Olonets": "Olonyec",
    "Omsk": "Omszk", "Orel": "Orjol", "Pechora": "Pecsora", "Pskov": "Pszkov", "Roslavl": "Roszlavl",
    "Rostov": "Rosztov", "Ryazan": "Rjazany", "Rzhev": "Rzsev", "Saratov": "Szaratov",
    "Semipalatinsk": "Szemipalatyinszk", "Smolensk": "Szmolenszk", "Sochi": "Szocsi", "Stavropol": "Sztavropol",
    "Surgut": "Szurgut", "Tikhvin": "Tyihvin", "Tobolsk": "Tobolszk", "Tomsk": "Tomszk", "Tyumen": "Tyumeny",
    "Ural'sk": "Uralszk", "Ust Urt": "Usztyurt", "Verkhoyansk": "Verhojanszk", "Vitebsk": "Vityebszk",
    "Volkhov": "Volhov", "Voronezh": "Voronyezs", "Yamalia": "Jamal", "Yaroslavl": "Jaroszlavl",
    "Yeniseisk": "Jenyiszejszk", "Tashauz": "Tasauz",
    # --- Ukrajna, Belorusszia ---
    "Cherkasy": "Cserkaszi", "Chernigov": "Csernyihiv", "Dnipropetrovsk": "Jekatyerinoszlav", "Kherson": "Herszon",
    "Nikolayev": "Mikolajiv", "Proskuriv": "Proszkurov", "Stalino": "Juzovka", "Sumy": "Szumi",
    "Vinnytsia": "Vinnyica", "Voroshilovgrad": "Luhanszk", "Zaporozhe": "Alekszandrovszk", "Zhytomyr": "Zsitomir",
    "Bobruysk": "Bobrujszk", "Minsk": "Minszk", "Mozyr": "Mozir",
    # --- Távol-Kelet, Mongólia ---
    "Birobidzhan": "Tyihonykaja", "Chita": "Csita", "Khabarovsk": "Habarovszk", "Kolyma": "Kolima",
    "Magadan": "Nagajevo", "Nikolayevsk": "Nyikolajevszk", "Okhotsk": "Ohotszk",
    "Ulaanbaatar": "Urga", "Khovd": "Kobdo", "Shanghai": "Sanghaj",
    # --- Kína (az országnevekhez igazodó magyar átírás, 1921-es nevek) ---
    "Peiping": "Peking", "Nanjing": "Nanking", "Wuhan": "Hankou", "Suzhou": "Szucsou", "Jinan": "Csinan",
    "Chongqing": "Csungking", "Chengdu": "Csengtu", "Sichuan": "Szecsuan", "Guangdong": "Kuangtung",
    "Guangzhou": "Kanton", "Guangxi": "Kuanghszi", "Yunnan": "Jünnan", "Guizhou": "Kujcsou", "Fujian": "Fucsien",
    "Zhejiang": "Csöcsiang", "Jiangsu": "Csiangszu", "Jiangxi": "Csianghszi", "Hubei": "Hupej", "Henan": "Honan",
    "Anhui": "Anhuj", "Gansu": "Kanszu", "Ningxia": "Ninghszia", "Qinghai": "Csinghaj", "Urumqi": "Tihua",
    "Xian": "Hszian", "Qingdao": "Csingtao", "Liaoning": "Fengtien",
    # --- Brit India ---
    "Arunachal Pradesh": "Északkeleti határvidék", "Rajahsthan": "Rádzsputána", "Peshawar": "Pesavar",
    "Waziristan": "Vazirisztán", "Gujarat": "Gudzsarát", "Hyderabad": "Haidarábád", "Federated Shan": "Sán államok",
    "Kentung and Yawnghwe": "Kengtung és Yawnghwe", "Kolhapur and Deccan": "Kolhapur és Dekkán",
    # --- Közel-Kelet, Törökország, Balkán ---
    "Isztambul": "Konstantinápoly", "Izmir": "Szmirna", "Tunceli": "Dersim", "Jordánia": "Transzjordánia",
    "Mőszia": "Mözia", "Aswan": "Asszuán", "Matrouh": "Mersza Matruh", "Khartoum": "Kartúm", "Qandahar": "Kandahár",
    "Bahrain": "Bahrein", "Kuwait": "Kuvait", "Qatar": "Katar", "Abu Dhabi": "Abu-Dzabi",
    # --- Gyarmatok és kisebb országok angolul maradt nevei ---
    "Cameroon": "Kamerun", "Bhutan": "Bhután", "Bechuanaland": "Becsuánaföld", "Cuba": "Kuba",
    "El Salvador": "Salvador", "Nepal": "Nepál", "Liberia": "Libéria", "Malawi": "Nyaszaföld", "Ghana": "Aranypart",
    "Somaliland": "Szomáliföld", "Senegal": "Szenegál", "Mauritania": "Mauritánia", "Chad": "Csád",
    "French India": "Francia India", "St Pierre and Miquelon": "Saint-Pierre és Miquelon",
    "Dutch Papua": "Holland Pápua", "Medan and Riouw": "Medan és Riau", "Bangkok State": "Bangkok",
}

# azonos angol név, más régió: az USA-beli Georgia nem Grúzia
_KIVETEL = {("Georgia", "USA")}


def magyar_nev(nev: str, tulajdonos_tag: str = "") -> str:
    nev = (nev or "").strip()
    if (nev, tulajdonos_tag) in _KIVETEL:
        return nev
    nev = REGIO_HU.get(nev, nev)
    return REGIO_1921.get(nev, nev)
