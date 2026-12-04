package com.retr0;

import android.util.Log;

import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Project RETR0 - store catalogue for preservation grants (independently written; STORE_PRESERVATION_GRANTS SP-22).
 *
 * The game lists a store product only when the Nimble catalogue (Google Play pricing of EA's product list) contains
 * one of its SKUs (NimbleMTX::BuildValidatedProductList). With EA's services gone that catalogue is missing or
 * nearly empty (run 49: the SHIELD K1 matched 2 / 551 products, so Gold, R$ and M$ packages and currency packs were
 * not shown). The currency products are granted for free by the native store-grant patch, so they need no price:
 * this adds one catalogue item per allow-listed product (SKU from the game's own store catalogue, seed file 12),
 * priced "FREE", to the list GooglePlay.getAvailableCatalogItems() returns. Items already present are kept, others
 * are untouched. Fields are set by reflection because GooglePlayCatalogItem is package-private in Nimble.
 */
public final class Catalog {
    private static final String TAG = "RETR0";

    // product id -> SKU (sku_row from the store catalogue). Same allow-list as the native grant patch:
    // R$ 10045-10050, Gold 10051-10057, M$ 10461-10466, currency packs 10061-10063, 10988, 10989.
    private static final String[] SKUS = {
        "RR3IOS_Grind_1_ROW", "RR3IOS_Grind_2_ROW", "RR3IOS_Grind_3_ROW",
        "RR3IOS_Grind_4_ROW", "RR3IOS_Grind_5_ROW", "RR3IOS_Grind_6_ROW",
        "RR3IOS_Premium_1_ROW", "RR3IOS_Premium_2_ROW", "RR3IOS_Premium_3_ROW",
        "RR3IOS_Premium_4_ROW", "RR3IOS_Premium_5_ROW", "RR3IOS_Premium_6_ROW",
        "RR3iOS_ExclusivePlayerOffer_ROW",
        "com.ea.mtx.500011175", "com.ea.mtx.500011181", "com.ea.mtx.500011107",
        "com.ea.mtx.500011127", "com.ea.mtx.500011159", "com.ea.mtx.500011165",
        "RR3IOS_Currency_ROW", "RR3IOS_Currency_2_ROW", "RR3IOS_Currency_3_ROW",
        "com.ea.mtx.500069449", "com.ea.mtx.500069443",
        // Store price slots for the RETR0 server's pack sales (SP-24): the 40 lowest "type:adjustable_pack"
        // products, 10426-10435, 10437-10446, 10467-10476, 10605-10614. Must match SALE_SLOTS in
        // retr0_local_service.py.
        "com.ea.mtx.500007689", "com.ea.mtx.500007695", "com.ea.mtx.500007754", "com.ea.mtx.500007755",
        "com.ea.mtx.500007751", "com.ea.mtx.500007704", "com.ea.mtx.500007707", "com.ea.mtx.500007659",
        "com.ea.mtx.500007675", "com.ea.mtx.500007713", "com.ea.mtx.500008283", "com.ea.mtx.500008288",
        "com.ea.mtx.500008294", "com.ea.mtx.500008241", "com.ea.mtx.500008249", "com.ea.mtx.500008268",
        "com.ea.mtx.500008263", "com.ea.mtx.500008272", "com.ea.mtx.500008237", "com.ea.mtx.500008254",
        "com.ea.mtx.500011134", "com.ea.mtx.500011140", "com.ea.mtx.500011099", "com.ea.mtx.500011101",
        "com.ea.mtx.500011114", "com.ea.mtx.500011120", "com.ea.mtx.500011184", "com.ea.mtx.500011188",
        "com.ea.mtx.500011146", "com.ea.mtx.500011148", "com.ea.mtx.500058524", "com.ea.mtx.500058516",
        "com.ea.mtx.500058523", "com.ea.mtx.500059053", "com.ea.mtx.500059052", "com.ea.mtx.500059051",
        "com.ea.mtx.500059050", "com.ea.mtx.500059049", "com.ea.mtx.500061259", "com.ea.mtx.500061306",
        // Store price slots for recommended (VIP) rec packs (SP-25): all 33 "type:adhoc" products, 10571-10603.
        // The game builds "type:adhoc,contained_type:rec_pack,id:N" itself (0x13f9ac4) and prices the offer in one
        // of these slots; the native grant awards it (SP-23).
        "com.ea.mtx.500049343", "com.ea.mtx.500049344", "com.ea.mtx.500049345", "com.ea.mtx.500049346",
        "com.ea.mtx.500049337", "com.ea.mtx.500049338", "com.ea.mtx.500049339", "com.ea.mtx.500049340",
        "com.ea.mtx.500049341", "com.ea.mtx.500049342", "com.ea.mtx.500049421", "com.ea.mtx.500049392",
        "com.ea.mtx.500049426", "com.ea.mtx.500049395", "com.ea.mtx.500049403", "com.ea.mtx.500049375",
        "com.ea.mtx.500049404", "com.ea.mtx.500049410", "com.ea.mtx.500049381", "com.ea.mtx.500049413",
        "com.ea.mtx.500049268", "com.ea.mtx.500049276", "com.ea.mtx.500049252", "com.ea.mtx.500049258",
        "com.ea.mtx.500049296", "com.ea.mtx.500049281", "com.ea.mtx.500049282", "com.ea.mtx.500049263",
        "com.ea.mtx.500049274", "com.ea.mtx.500049247", "com.ea.mtx.500049222", "com.ea.mtx.500049223",
        "com.ea.mtx.500049219",
    };

    private static boolean logged;

    private Catalog() {}

    /** Called from GooglePlay.getAvailableCatalogItems() on its return value (which may be null). */
    @SuppressWarnings({"unchecked", "rawtypes"})
    public static List augment(List items) {
        try {
            List out = items == null ? new ArrayList() : new ArrayList(items);
            Set<String> have = new HashSet<String>();
            Class<?> cls = Class.forName("com.ea.nimble.mtx.googleplay.GooglePlayCatalogItem");
            Field sku = field(cls, "mSku");
            for (Object o : out) {
                if (cls.isInstance(o)) {
                    have.add(String.valueOf(sku.get(o)));
                }
            }
            Constructor<?> ctor = cls.getDeclaredConstructor();
            ctor.setAccessible(true);
            Class<?> typeCls = Class.forName("com.ea.nimble.mtx.NimbleCatalogItem$ItemType");
            Object consumable = Enum.valueOf((Class<Enum>) typeCls, "CONSUMABLE");
            Field title = field(cls, "mTitle"), price = field(cls, "mPriceWithCurrencyAndFormat");
            Field decimal = field(cls, "mPriceDecimal"), type = field(cls, "mItemType");
            Field free = field(cls, "mIsFree"), info = field(cls, "mAdditionalInfo");
            int added = 0;
            for (String s : SKUS) {
                if (have.contains(s)) {
                    continue;
                }
                Object it = ctor.newInstance();
                sku.set(it, s);
                title.set(it, s);
                price.set(it, "FREE");
                decimal.setFloat(it, 0f);
                type.set(it, consumable);
                free.setBoolean(it, true);
                ((Map<String, Object>) info.get(it)).put("localCurrency", "USD");
                out.add(it);
                added++;
            }
            if (!logged) {
                logged = true;
                Log.i(TAG, "RETR0 catalogue: " + (items == null ? 0 : items.size()) + " Nimble items + " + added
                        + " preservation-grant items");
            }
            return out;
        } catch (Throwable t) {
            Log.w(TAG, "RETR0 catalogue: not added: " + t);
            return items;
        }
    }

    private static Field field(Class<?> c, String name) throws NoSuchFieldException {
        Field f = c.getDeclaredField(name);
        f.setAccessible(true);
        return f;
    }
}
