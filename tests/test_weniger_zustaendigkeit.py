"""Paket 2.3: a new manager for one part with one search field, a direct preview and no tick box."""
import re
import unittest
from unittest.mock import patch
from tests import test_goal_workflow as fixtures
from tests import test_part_changes as changes
from webapp.services import part_changes,part_responsibilities as parts


class NewManagerTest(unittest.TestCase):
    setUp=fixtures.GoalWorkflowTest.setUp
    tearDown=fixtures.GoalWorkflowTest.tearDown
    token=changes.PartChangeTest.token
    prepared=changes.PartChangeTest.prepared

    def url(self,kind='outlook'):
        return f'/arbeit/dialogteile/{self.case_id}/{kind}'

    def search(self,query,kind='outlook',**fields):
        part=parts.resolve(self.db,self.case_id,kind)
        return self.client.post(self.url(kind),data={'csrf_token':self.csrf,'action':'search','manager_query':query,
            'revision':part['responsibility_revision'],'form_org_source':part['form_org_source'],**fields})

    def apply(self,token,kind='outlook'):
        return self.client.post(self.url(kind),data={'csrf_token':self.csrf,'action':'apply','change_token':token})

    def manager(self,kind='outlook'):
        return parts.resolve(self.db,self.case_id,kind)['manager_pn']

    def test_form_has_one_search_field_and_no_manager_list_or_org_choice(self):
        html=self.client.get(self.url()).text
        form=html[html.index('id="aendern"'):html.index('id="zeitraum-aendern"')]
        self.assertIn('Neue Führungskraft <span class="field-mark">(Pflicht)</span>',form)
        self.assertIn('name="manager_query"',form)
        self.assertNotIn('<select',form)
        self.assertNotIn('OE übernehmen von',html)
        self.assertNotIn('(freiwillig)</span><input data-lookup',form)

    def test_one_hit_leads_straight_to_preview_and_saves_without_tick_box(self):
        part=parts.resolve(self.db,self.case_id,'outlook')
        preview=self.search('Nachname4')
        self.assertIn('noch nicht gespeichert',preview.text)
        self.assertIn(f"Ausblick {part['outlook_year']} von {part['first_name']} {part['last_name']}: "
                      'zuständig neu Rufname4 Nachname4 statt Rufname6 Nachname6.',preview.text)
        self.assertIn('Rufname4 Nachname4 als zuständig speichern',preview.text)
        self.assertIn('>Abbrechen</a>',preview.text)
        self.assertNotIn('type="checkbox"',preview.text)
        self.assertNotIn('Gezeigte Zuordnung',preview.text)
        self.assertEqual(self.manager(),'111116')
        saved=self.apply(self.token(preview))
        self.assertEqual(saved.status_code,302)
        self.assertEqual(self.manager(),'111114')
        page=self.client.get(saved.headers['Location']).text
        self.assertIn('Gespeichert.',page)

    def test_saving_decides_the_open_intakes_again(self):
        # An intake held because of the manager of this part must not wait for «Neu auswerten».
        token=self.token(self.search('Nachname4'))
        with patch('webapp.part_routes.return_decisions.after_change_in_app') as again:
            self.assertEqual(self.apply(token).status_code,302)
        again.assert_called_once()

    def test_personnel_number_finds_the_person_too(self):
        preview=self.search('111114')
        self.assertIn('Rufname4 Nachname4 als zuständig speichern',preview.text)

    def test_several_hits_are_a_list_with_one_button_each_and_never_the_current_manager(self):
        page=self.search('Rufname')
        self.assertEqual(page.status_code,200)
        self.assertIn('id="manager-hits-title"',page.text)
        hits=re.findall(r'<button class="button button--quiet" name="manager_pn" value="(\d+)"',page.text)
        self.assertGreater(len(hits),1)
        self.assertNotIn('111116',hits)
        self.assertIn('Rufname4 Nachname4 wählen',page.text)
        self.assertIn('autofocus',page.text[page.text.index('id="manager-hits-title"'):])
        form=re.search(r'<form method="post"><input type="hidden" name="csrf_token".*?</form>',
                       page.text[page.text.index('id="manager-hits-title"'):],re.S).group(0)
        fields=dict(re.findall(r'<input type="hidden" name="([a-z_]+)" value="([^"]*)"',form))
        self.assertEqual(fields['action'],'preview')
        preview=self.client.post(self.url(),data={**fields,'manager_pn':'111114'})
        self.assertIn('Rufname4 Nachname4 als zuständig speichern',preview.text)
        self.assertEqual(self.manager(),'111116')

    def test_more_hits_than_the_limit_are_cut_with_a_hint(self):
        found=part_changes.manager_search(self.db,'Rufname','111116',limit=2)
        self.assertEqual(len(found['rows']),2);self.assertTrue(found['more'])
        self.assertNotIn('111116',[row['pn'] for row in found['rows']])

    def test_empty_search_shows_the_message_at_the_field(self):
        page=self.search('   ')
        self.assertIn('aria-invalid="true" aria-describedby="manager-query-error"',page.text)
        self.assertIn('id="manager-query-error" role="alert">Bitte einen Namen oder eine Personalnummer eingeben.',page.text)
        self.assertNotIn('noch nicht gespeichert',page.text)

    def test_no_hit_and_only_the_current_manager_say_what_to_try(self):
        page=self.search('Niemandsname')
        self.assertIn('Niemand gefunden für «Niemandsname». Versuch es mit dem Nachnamen oder der Personalnummer.',page.text)
        page=self.search('Nachname6')
        self.assertIn('Gefunden wurde nur Rufname6 Nachname6, die bisherige Führungskraft.',page.text)
        self.assertNotIn('<button class="button button--quiet" name="manager_pn" value="111116"',page.text)

    def test_like_wildcards_are_plain_text(self):
        self.assertEqual(part_changes.manager_search(self.db,'%','111116')['rows'],[])
        self.assertEqual(part_changes.manager_search(self.db,'Rufname_','111116')['rows'],[])

    def test_org_source_stays_as_it_was_and_can_be_changed_under_more(self):
        before=parts.resolve(self.db,self.case_id,'outlook')
        preview=self.search('Nachname4')
        self.assertIn('Mehr: OE auf dem Formular und alle Angaben',preview.text)
        self.assertIn('Ein Führungswechsel aus dem Stammdaten-Abgleich hält es gleich.',preview.text)
        self.apply(self.token(preview))
        after=parts.resolve(self.db,self.case_id,'outlook')
        self.assertEqual((after['manager_pn'],after['form_org_source']),('111114',before['form_org_source']))

    def test_period_and_reason_under_more_travel_with_the_search(self):
        part=parts.resolve(self.db,self.case_id,'outlook')
        start=part['period_start'][:4]+'-03-01'
        preview=self.search('Nachname4',period_start=start,reason='Teamwechsel im März')
        self.assertIn('Zeitraum neu 01.03.',preview.text);self.assertIn('Teamwechsel im März',preview.text)
        self.apply(self.token(preview))
        after=parts.resolve(self.db,self.case_id,'outlook')
        self.assertEqual((after['manager_pn'],after['period_start']),('111114',start))

    def test_change_in_another_window_is_still_refused(self):
        preview=self.search('Nachname4')
        token=self.token(preview)
        # Second window: the part moves to another manager meanwhile.
        part=parts.resolve(self.db,self.case_id,'outlook')
        parts.assign(self.db,self.case_id,kind='outlook',manager_pn='111117',form_org_source=part['form_org_source'],
                     period_start=part['period_start'],period_end=part['period_end'],
                     expected_revision=part['responsibility_revision'],reason='')
        response=self.apply(token)
        self.assertEqual(self.manager(),'111117')
        page=self.client.get(self.url()).text if response.status_code==302 else response.text
        self.assertIn('inzwischen geändert',page)

    def test_preview_says_what_follows_for_the_dispatch(self):
        preview=self.search('Nachname4')
        self.assertRegex(preview.text,r'Die Unterlagen gehen mit dem nächsten (Nachversand|Versand) an Rufname4 Nachname4\.')
        self.db.execute("UPDATE employees SET email='' WHERE pn='111114'");self.db.commit()
        preview=self.search('Nachname4')
        self.assertIn('Für Rufname4 Nachname4 ist keine Mailadresse hinterlegt.',preview.text)

    def test_a_manager_who_received_the_part_gets_nothing_new(self):
        self.prepared('send')
        part=parts.resolve(self.db,self.case_id,'outlook')
        start=part['period_start'][:4]+'-03-01'
        preview=self.client.post(self.url(),data={'csrf_token':self.csrf,'action':'preview','revision':part['responsibility_revision'],
            'manager_pn':part['manager_pn'],'form_org_source':part['form_org_source'],'period_start':start,'period_end':part['period_end']})
        self.assertIn('Rufname6 Nachname6 hat die Unterlagen dieses Teils schon erhalten. Mit dem Speichern geht nichts neu hinaus.',preview.text)
        self.assertIn('Änderung für diesen Ausblick speichern',preview.text)


if __name__=='__main__':
    unittest.main()
