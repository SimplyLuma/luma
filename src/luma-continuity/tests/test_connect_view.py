import unittest

from luma_continuity.connect_view import (device_icon, discoverable_subtitle, format_phone, held_rows, held_things, held_types, paused_question,
                                         profile_subtitles,
                                         not_synced_text, paused_services, service_subtitle, sign_in_subtitle, stable, when_text)


class ConnectViewTest(unittest.TestCase):
    def test_refresh_bookkeeping_is_not_a_visible_change(self):
        first = {'generation': 1, 'observed_at': 10, 'profile': {'name': 'A', 'observed_at': 10},
                 'sessions': {'items': [{'id': 's', 'observed_at': 3}]}, 'valid_until': 5.0}
        second = {'generation': 2, 'observed_at': 20, 'profile': {'name': 'A', 'observed_at': 20},
                  'sessions': {'items': [{'id': 's', 'observed_at': 9}]}, 'valid_until': 9.0}
        self.assertEqual(stable(first), stable(second))
        second['profile']['name'] = 'B'
        self.assertNotEqual(stable(first), stable(second))

    def test_service_subtitles_say_what_happened(self):
        self.assertEqual(service_subtitle({'id': 'notes', 'enabled': False}), 'Off')
        self.assertEqual(service_subtitle({'id': 'notes', 'enabled': True}), 'Waiting for the first sync')
        synced = service_subtitle({'id': 'photos', 'enabled': True, 'last_success_at': 1789435408, 'item_count': 90})
        self.assertTrue(synced.startswith('Synced ') and synced.endswith(' · 90 photos'), synced)
        # A count of nothing, and a calendar count, say nothing extra.
        self.assertNotIn('·', service_subtitle({'id': 'contacts', 'enabled': True, 'last_success_at': 1789435408, 'item_count': 0}))
        self.assertNotIn('·', service_subtitle({'id': 'calendar', 'enabled': True, 'last_success_at': 1789435408, 'item_count': 3}))

    def test_times_read_naturally(self):
        self.assertEqual(when_text(None), 'Not yet')
        self.assertEqual(when_text(True), 'Not yet')
        self.assertTrue(when_text(86400 * 3, prefix='Synced ').startswith('Synced '))

    def test_devices_get_a_phone_or_computer_glyph(self):
        self.assertEqual(device_icon('Fairphone 6'), 'luma-connect-phone-symbolic')
        self.assertEqual(device_icon('ThinkPad X1 Carbon'), 'luma-connect-laptop-symbolic')
        self.assertEqual(device_icon(''), 'luma-connect-laptop-symbolic')

    # The profile rows only ever repeat what the hub says is verified.
    GITHUB = {'provider': 'github', 'name': 'GitHub', 'manage_url': 'https://github.com/settings/security'}

    def profile(self, **overrides):
        base = {'name': 'alex-r', 'name_source': 'sign_in', 'email': 'alex@example.com', 'email_source': 'sign_in',
                'email_verified': True, 'email_verified_by': 'GitHub', 'sign_in_email': 'alex@example.com',
                'phone': None, 'phone_verified': False, 'discoverable_by_phone': False, 'phone_lookup': 'off',
                'sign_in': self.GITHUB, 'verification': {'email': False, 'phone': False, 'phone_lookup': False}}
        base.update(overrides)
        return base

    def test_phone_numbers_read_the_way_people_write_them(self):
        self.assertEqual(format_phone('+14155550199'), '+1 415-555-0199')
        self.assertEqual(format_phone('+442079460958'), '+442079460958')
        self.assertEqual(format_phone(None), '')
        self.assertEqual(format_phone('+1415555019'), '+1415555019')

    def test_profile_rows_say_what_is_verified_and_by_whom(self):
        rows = profile_subtitles(self.profile())
        self.assertEqual(rows, {'name': 'alex-r', 'email': 'alex@example.com · Verified by GitHub', 'phone': 'Not added'})
        typed = profile_subtitles(self.profile(email='a@luma.example', email_source='profile', email_verified=False,
                                               email_verified_by=None, phone='+14155550199'))
        self.assertEqual(typed['email'], 'a@luma.example · Not verified')
        self.assertEqual(typed['phone'], '+1 415-555-0199 · Not verified')
        self.assertEqual(profile_subtitles(None), {'name': 'No name', 'email': 'Not added', 'phone': 'Not added'})

    def test_the_discoverability_switch_never_promises_more_than_today(self):
        self.assertEqual(discoverable_subtitle(self.profile()), 'Add a phone number first.')
        with_phone = self.profile(phone='+14155550199')
        self.assertIn('once it’s verified', discoverable_subtitle(with_phone))
        waiting = discoverable_subtitle(self.profile(phone='+14155550199', discoverable_by_phone=True, phone_lookup='waiting_for_verification'))
        self.assertEqual(waiting, 'On. It starts once your number is verified, and Luma can’t verify numbers yet.')
        self.assertEqual(discoverable_subtitle(self.profile(phone='+14155550199', discoverable_by_phone=True, phone_verified=True,
                                                            phone_lookup='on', verification={'phone': True, 'phone_lookup': True})),
                         'People who have your number can find you in Messages.')

    def test_sign_in_names_where_the_password_lives(self):
        self.assertEqual(sign_in_subtitle(self.profile()), 'GitHub · Your password and two-step verification are managed by GitHub')
        self.assertEqual(sign_in_subtitle(self.profile(sign_in={'provider': 'luma-connect', 'name': 'Luma Connect', 'manage_url': None})), 'Luma Connect')

    @staticmethod
    def held(*ids, reason='owner-unknown', count=5):
        return [{'id': i, 'held_reason': reason, 'local_count': count} for i in ids] + [{'id': 'photos', 'held_reason': None}]

    def test_things_whose_account_is_not_known(self):
        row, = held_rows(self.held('notes', 'contacts', 'calendar'), 'this phone')
        self.assertEqual((row['title'], row['detail']), ('Notes, contacts and calendars are paused',
                                                         'Luma can’t tell which account they belong to.'))
        row, = held_rows(self.held('notes', count=1), 'this phone')
        self.assertEqual((row['title'], row['detail']), ('One note is paused', 'Luma can’t tell which account it belongs to.'))
        self.assertEqual(held_things(self.held('notes', 'leaf-books'))[0], 'notes and books')

    def test_the_question_is_only_for_what_this_host_takes_an_answer_for(self):
        ask = lambda *ids, **more: [{**item, 'answers': True, **more} for item in self.held(*ids)[:-1]]
        self.assertIsNone(paused_question(self.held('notes'), 'Alex', 'this computer'), 'an older host')
        rows = ask('notes') + self.held('messages')
        self.assertEqual(paused_question(rows, 'Alex', 'this computer')['services'], ['notes'])
        self.assertEqual([(row['title'], row['action'], row['do']) for row in held_rows(rows, 'this computer')],
                         [('Notes are paused', 'Choose…', ('paused', None)), ('Messages are paused', None, None)])
        self.assertEqual(held_rows(rows, 'this computer')[0]['detail'], 'Luma can’t tell which account they belong to.')
        self.assertEqual(held_rows(rows, 'this computer')[1]['detail'], 'Luma can’t tell which account they belong to.')
        kept = ask('notes', answer='keep')
        self.assertEqual(held_rows(kept, 'this computer'), [])
        after = held_rows(kept + self.held('messages'), 'this computer')
        self.assertEqual([(row['title'], row['action']) for row in after], [('Messages are paused', None)], 'what the answer was not for')
        self.assertEqual(paused_question(kept, 'Alex', 'this computer')['services'], ['notes'])

    def test_the_question(self):
        asked = lambda *ids, **more: [{**item, 'answers': True} for item in self.held(*ids, **more)]
        three = paused_question(asked('notes', 'contacts', 'calendar'), 'Alex', 'this phone')
        self.assertEqual(three['title'], 'Sync what’s on this phone?')
        self.assertEqual(three['body'], 'Luma can’t tell which account these notes, contacts and calendars belong to, so they’re '
                         'paused. If they’re yours, Luma can sync them with Alex’s account.')
        self.assertEqual((three['keep'], three['sync']), ('Keep Them Here', 'Sync Them'))
        self.assertEqual(three['services'], ['calendar', 'contacts', 'notes'])
        one = paused_question(asked('notes', count=1), '', 'this computer', later=True)
        self.assertEqual(one['body'], 'Luma can’t tell which account this note belongs to, so it’s paused. '
                         'If it’s yours, Luma can sync it with your account. You can change this later in Luma Connect.')
        self.assertEqual((one['keep'], one['sync']), ('Keep It Here', 'Sync It'))
        self.assertIsNone(paused_question(asked('notes', reason='other-account'), 'Alex', 'this computer'))

    def test_what_connect_sync_holds_joins_the_rows(self):
        state = {'held': {'passwords': {'held': 'x', 'held_reason': 'other-account', 'local_count': 3}, 'wifi': {'held_reason': 'other-account', 'local_count': 0},
                          'continue': {'held_reason': 'owner-unknown'}, 'later': {'held_reason': 'owner-unknown'}, 'apps': 'x'}}
        rows = held_rows([*self.held('notes'), *held_types(state)], 'this computer')
        self.assertEqual([row['title'] for row in rows], ['Notes and open items are paused', 'These passwords belong to another Luma account'])
        for odd in (None, {}, {'held': None}, {'held': []}):
            self.assertEqual(held_types(odd), [])

    def test_passwords_have_a_row_of_their_own(self):
        held = {kind: {'held_reason': 'owner-unknown', 'answers': True, 'local_count': 2} for kind in ('app_data', 'passwords', 'wifi', 'settings')}
        rows = held_rows(held_types({'held': held}), 'this computer')
        self.assertEqual([(row['title'], row['do']) for row in rows], [
            ('Apps’ files and settings are paused', ('paused', None)), ('Passwords and Wi-Fi networks are paused', ('paused', 'secrets'))])

    def test_things_only_on_this_device(self):
        def said(count, name='Alex', **more):
            return [(row['title'], row['detail']) for row in held_rows([{'id': 'notes', 'withheld_count': count, **more}], 'this computer', name)]
        self.assertEqual(said(3), [('3 notes are only on this computer', 'They aren’t in Alex’s account. Edit one to sync it.')])
        self.assertEqual(said(1, None), [('1 note is only on this computer', 'It isn’t in your account. Edit it to sync it.')])
        self.assertEqual(said(0) + said(None), [])
        self.assertEqual(len(said(3, held_reason='owner-unknown')), 1)

    def test_another_accounts_things(self):
        row, = held_rows(self.held('notes', reason='other-account'), 'this computer')
        self.assertIsNone(row['action'])
        self.assertEqual(row['title'], 'These notes belong to another Luma account')
        self.assertEqual(row['detail'], 'They stay on this computer and don’t sync. Sign in to that account again to sync them.')
        row, = held_rows(self.held('notes', reason='other-account', count=1), 'this TV')
        self.assertEqual(row['title'], 'This note belongs to another Luma account')
        self.assertEqual(row['detail'], 'It stays on this TV and doesn’t sync. Sign in to that account again to sync it.')

    def test_what_may_hold_another_accounts_changes(self):
        row, = held_rows(self.held('messages', 'calls', reason='changed-meanwhile', count=None), 'this computer')
        self.assertEqual((row['title'], row['detail']), ('Messages and calls are paused',
                         'They may include changes made while another Luma account was signed in.'))

    def test_music_servers_come_back_through_tide(self):
        rows = self.held('messages') + self.held('tide-sources')
        rows = [{**row, 'reconnect': True} if row['id'] == 'tide-sources' else row for row in rows]
        self.assertEqual([(row['title'], row['detail']) for row in held_rows(rows, 'this computer')], [
            ('Messages are paused', 'Luma can’t tell which account they belong to.'),
            ('Music servers are paused', 'Luma can’t tell which account they belong to. Remove them in Tide and add them again to sync them.')])
        row, = held_rows([{**self.held('tide-sources', count=1)[0], 'reconnect': True}], 'this phone')
        self.assertTrue(row['detail'].endswith('it belongs to. Remove it in Tide and add it again to sync it.'))
        row, = held_rows(self.held('messages', 'tide-sources'), 'this computer')
        self.assertNotIn('Tide', row['detail'])

    def test_photos_are_named_like_the_others(self):
        rows = [{**row, 'answers': True} for row in self.held('notes') + self.held('photos')[:1]]
        question = paused_question(rows, 'Alex', 'this computer')
        self.assertIn('these notes and photos belong to', question['body'])
        self.assertEqual(question['services'], ['notes', 'photos'])

    def test_more_photos_than_sync_takes(self):
        row, = held_rows(self.held('photos', reason='too-many', count=20001), 'this computer')
        self.assertEqual((row['title'], row['detail'], row['action']), ('Photos are paused',
            'There are more than 20,000 on this computer, or there and in your account together. Luma can’t sync that many yet.', None))

    def test_being_checked_and_any_reason_not_known_here(self):
        for reason in ('checking', 'made-up-later'):
            row, = held_rows(self.held('notes', reason=reason), 'this computer')
            self.assertEqual((row['title'], row['detail'], row['action']), (
                'Notes are paused', 'Luma is checking them against your account. They sync again when that’s done.', None))
        row, = held_rows(self.held('photos', 'messages', 'calls', reason='checking', count=None), 'this computer')
        self.assertEqual(row['title'], 'Photos, messages and calls are paused')
        row, = held_rows(self.held('notes', reason='checking', count=1), 'this computer')
        self.assertEqual((row['title'], row['detail']), (
            'One note is paused', 'Luma is checking it against your account. It syncs again when that’s done.'))
        self.assertEqual(len(held_rows(self.held('photos', reason='checking', count=0), 'this computer')), 1)
        self.assertEqual(len(held_rows(self.held('notes', reason='checking') + self.held('contacts')
                                       + self.held('photos', reason='other-account'), 'this computer')), 3)

    def test_a_paused_service_waits_for_no_sync(self):
        on = [{**item, 'enabled': True} for item in self.held('notes', 'contacts')]
        self.assertEqual([service_subtitle(item) for item in on], ['Paused on this device'] * 2 + ['Waiting for the first sync'])
        self.assertEqual(service_subtitle({**on[0], 'enabled': False, 'last_success_at': 1789435408}), 'Off')
        self.assertEqual(service_subtitle({**on[0], 'last_success_at': 1789435408}), 'Paused on this device')
        self.assertEqual([item['id'] for item in paused_services([*on, {**on[0], 'id': 'calls', 'enabled': False}])], ['notes', 'contacts'])
        self.assertEqual(not_synced_text(on), 'Waiting for the first sync')
        self.assertEqual(not_synced_text([*on[:2], {'id': 'photos', 'enabled': False}]), 'Paused on this device')
        self.assertEqual(not_synced_text(None), 'Waiting for the first sync')

    def test_an_older_host_and_an_empty_library_show_no_row(self):
        for services in (None, [{'id': 'notes', 'held': 'x'}], self.held('notes', count=0)):
            self.assertEqual(held_rows(services, 'this computer'), [])



class StartQuestionTests(unittest.TestCase):
    def test_only_while_there_is_no_answer(self):
        from luma_continuity.connect_cloud_contract import command_plan
        from luma_continuity.connect_view import start_question
        for report in (None, {}, {'start_question': None}):
            self.assertIsNone(start_question(report))
        said = start_question({'start_question': {'services': ['notes']}})
        self.assertIn('Luma could read them', said['body'])
        self.assertEqual(command_plan({'operation': 'start', 'values': {'on': False}})[0], ['start', 'later'])
        with self.assertRaises(ValueError):
            command_plan({'operation': 'start', 'values': {'on': 'yes'}})


if __name__ == '__main__':
    unittest.main()
