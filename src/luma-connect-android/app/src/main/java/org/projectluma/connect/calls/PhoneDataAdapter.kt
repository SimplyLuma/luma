package org.projectluma.connect.calls

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.provider.CallLog
import android.provider.ContactsContract
import org.projectluma.connect.protocol.Adapter
import org.projectluma.connect.protocol.ProtocolException

/**
 * `calls.read` (recent calls) and `contacts.read` for the paired computer.
 *
 * Shapes follow the computer's own records: a call is Prairie Phone's `CallRecord`
 * (uid, address, direction, started, duration, outcome) plus `display_name`; a contact is
 * Prairie's `ContactRecord` (uid, name, phone, email, organization, role, categories), the
 * shape `native.NativeContacts` answers for Luma phones.
 *
 * Live call state and control stay on Bluetooth hands-free (`bluetooth.bond`): Android lets
 * only the default dialer read or answer calls through Telecom, so this phone does not answer
 * `calls.read` snapshots or `calls.control`.
 *
 * Google Play allows READ_CALL_LOG only for default dialer and similar apps, so both
 * permissions are declared only in the `full` build; [available] is false in the Play build.
 */
class PhoneDataAdapter(private val context: Context) {
    fun all(): Map<String, Adapter> = buildMap {
        if (declared(context, Manifest.permission.READ_CALL_LOG)) put("calls.read", { _, payload -> calls(payload) })
        if (declared(context, Manifest.permission.READ_CONTACTS)) put("contacts.read", { _, payload -> contacts(payload) })
    }

    private fun limit(payload: Map<String, Any?>): Int {
        val value = payload["limit"] as? Long ?: throw ProtocolException("limit")
        if (value !in 1..100) throw ProtocolException("limit")
        return value.toInt()
    }

    private fun calls(payload: Map<String, Any?>): Map<String, Any?> {
        if (payload.keys != setOf("operation", "limit") || payload["operation"] != "history") throw ProtocolException("unsupported call query")
        val limit = limit(payload)
        requireGranted(Manifest.permission.READ_CALL_LOG)
        val rows = context.contentResolver.query(
            CallLog.Calls.CONTENT_URI,
            arrayOf(CallLog.Calls._ID, CallLog.Calls.NUMBER, CallLog.Calls.TYPE, CallLog.Calls.DATE, CallLog.Calls.DURATION, CallLog.Calls.CACHED_NAME),
            null, null, "${CallLog.Calls.DATE} DESC",
        )?.use { cursor ->
            buildList {
                while (size <= limit && cursor.moveToNext()) {
                    val type = cursor.getInt(2)
                    val incoming = type == CallLog.Calls.INCOMING_TYPE || type == CallLog.Calls.MISSED_TYPE ||
                        type == CallLog.Calls.REJECTED_TYPE || type == CallLog.Calls.BLOCKED_TYPE || type == CallLog.Calls.VOICEMAIL_TYPE
                    val duration = cursor.getLong(4)
                    add(mapOf(
                        "uid" to "android-call:${cursor.getLong(0)}",
                        // Withheld numbers are empty in the provider.
                        "address" to cursor.getString(1).orEmpty().take(64),
                        "display_name" to cursor.getString(5).orEmpty().take(512),
                        "direction" to if (incoming) "incoming" else "outgoing",
                        "started" to cursor.getLong(3) / 1000,
                        "duration" to duration,
                        "outcome" to when (type) {
                            CallLog.Calls.MISSED_TYPE -> "missed"
                            CallLog.Calls.REJECTED_TYPE -> "declined"
                            CallLog.Calls.BLOCKED_TYPE -> "blocked"
                            CallLog.Calls.VOICEMAIL_TYPE -> "voicemail"
                            else -> if (duration > 0) "answered" else if (incoming) "missed" else "unanswered"
                        },
                    ))
                }
            }
        }.orEmpty()
        return mapOf("calls" to rows.take(limit), "truncated" to (rows.size > limit))
    }

    private fun contacts(payload: Map<String, Any?>): Map<String, Any?> {
        if (payload.keys != setOf("search", "limit")) throw ProtocolException("unsupported contacts query")
        val search = payload["search"] as? String ?: throw ProtocolException("search")
        if (search.length > 128) throw ProtocolException("search")
        val limit = limit(payload)
        requireGranted(Manifest.permission.READ_CONTACTS)
        val uri = if (search.isEmpty()) ContactsContract.Contacts.CONTENT_URI
        else ContactsContract.Contacts.CONTENT_FILTER_URI.buildUpon().appendPath(search).build()
        val people = context.contentResolver.query(
            uri, arrayOf(ContactsContract.Contacts._ID, ContactsContract.Contacts.LOOKUP_KEY, ContactsContract.Contacts.DISPLAY_NAME_PRIMARY),
            null, null, "${ContactsContract.Contacts.DISPLAY_NAME_PRIMARY} COLLATE NOCASE ASC",
        )?.use { cursor ->
            buildList { while (size <= limit && cursor.moveToNext()) add(Triple(cursor.getLong(0), cursor.getString(1).orEmpty(), cursor.getString(2).orEmpty())) }
        }.orEmpty()
        val shown = people.take(limit)
        val details = details(shown.map { it.first })
        return mapOf(
            "contacts" to shown.map { (id, lookup, name) ->
                val detail = details[id] ?: Detail()
                mapOf(
                    "uid" to "android-contact:${lookup.ifEmpty { id.toString() }}".take(256),
                    "name" to name.take(512), "phone" to detail.phone.take(64), "email" to detail.email.take(320),
                    "organization" to detail.organization.take(256), "role" to detail.role.take(256), "categories" to emptyList<String>(),
                )
            },
            "truncated" to (people.size > limit),
        )
    }

    private data class Detail(val phone: String = "", val email: String = "", val organization: String = "", val role: String = "")

    /** First phone, email and organization per contact, primary rows first, in one provider query. */
    private fun details(ids: List<Long>): Map<Long, Detail> {
        if (ids.isEmpty()) return emptyMap()
        val found = HashMap<Long, Detail>()
        val data = ContactsContract.Data.CONTENT_URI
        context.contentResolver.query(
            data,
            arrayOf(ContactsContract.Data.CONTACT_ID, ContactsContract.Data.MIMETYPE, ContactsContract.Data.DATA1, ContactsContract.Data.DATA4),
            "${ContactsContract.Data.CONTACT_ID} IN (${ids.joinToString(",") { "?" }}) AND ${ContactsContract.Data.MIMETYPE} IN (?, ?, ?)",
            (ids.map(Long::toString) + listOf(
                ContactsContract.CommonDataKinds.Phone.CONTENT_ITEM_TYPE,
                ContactsContract.CommonDataKinds.Email.CONTENT_ITEM_TYPE,
                ContactsContract.CommonDataKinds.Organization.CONTENT_ITEM_TYPE,
            )).toTypedArray(),
            "${ContactsContract.Data.IS_SUPER_PRIMARY} DESC, ${ContactsContract.Data.IS_PRIMARY} DESC",
        )?.use { cursor ->
            while (cursor.moveToNext()) {
                val id = cursor.getLong(0)
                val value = cursor.getString(2).orEmpty()
                val current = found[id] ?: Detail()
                found[id] = when (cursor.getString(1)) {
                    ContactsContract.CommonDataKinds.Phone.CONTENT_ITEM_TYPE -> if (current.phone.isEmpty()) current.copy(phone = value) else current
                    ContactsContract.CommonDataKinds.Email.CONTENT_ITEM_TYPE -> if (current.email.isEmpty()) current.copy(email = value) else current
                    else -> if (current.organization.isEmpty()) current.copy(organization = value, role = cursor.getString(3).orEmpty()) else current
                }
            }
        }
        return found
    }

    private fun requireGranted(permission: String) {
        if (context.checkSelfPermission(permission) != PackageManager.PERMISSION_GRANTED) throw SecurityException("$permission not granted")
    }

    companion object {
        /** Whether this build declares [permission] (the `full` build declares call log and contacts; the Play build does not). */
        fun declared(context: Context, permission: String): Boolean = runCatching {
            @Suppress("DEPRECATION")
            context.packageManager.getPackageInfo(context.packageName, PackageManager.GET_PERMISSIONS)
                .requestedPermissions.orEmpty().contains(permission)
        }.getOrDefault(false)
    }
}
