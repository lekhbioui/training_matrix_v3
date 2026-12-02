from datetime import timedelta
from html.parser import HTMLParser

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Employee, ProductionLine, Task, TrainingRecord


class SearchControls(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inputs = []
        self.selects = {}
        self.current_select = None
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'input' and 'data-operator-search' in attrs:
            self.inputs.append(attrs)
        if tag == 'select':
            self.current_select = attrs.get('id')
            self.selects[self.current_select] = []
        if tag == 'option' and self.current_select:
            self.selects[self.current_select].append(attrs)
        if tag == 'script' and 'src' in attrs:
            self.scripts.append(attrs['src'])

    def handle_endtag(self, tag):
        if tag == 'select':
            self.current_select = None


class OperatorSearchIntegrationTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_user('search-owner', first_name='Chef', last_name='X')
        self.other = users.objects.create_user('search-other', first_name='Chef', last_name='Y')
        line = ProductionLine.objects.create(code='SEARCH', name='Search line')
        line.team_leaders.add(self.owner, self.other)
        self.employee = Employee.objects.create(
            first_name='Test', last_name='Operator', matricule='ABC-001',
            line=line, manager=self.owner,
        )
        self.forbidden = Employee.objects.create(
            first_name='Other', last_name='Operator', matricule='XYZ-999',
            line=line, manager=self.other,
        )
        task = Task.objects.create(code='SEARCH-TASK', title='Search task')
        task.lines.add(line)
        for employee in (self.employee, self.forbidden):
            employee.visible_lines.add(line)
            record = TrainingRecord.objects.create(
                employee=employee, task=task, level=0,
                date=timezone.localdate() - timedelta(days=190),
            )
            record.lines.add(line)
        self.client.force_login(self.owner)

    def test_three_pages_search_only_their_existing_authorized_options(self):
        for route, select_id in (
            ('training_record_create', 'id_employee'),
            ('team_leader_transfer', 'employeeSelect'),
            ('employees_to_requalify', 'employee_select'),
        ):
            with self.subTest(route=route):
                response = self.client.get(reverse(route))
                self.assertEqual(response.status_code, 200)
                controls = SearchControls()
                controls.feed(response.content.decode())
                self.assertEqual(len(controls.inputs), 1)
                self.assertEqual(controls.inputs[0]['data-operator-search'], select_id)
                self.assertNotIn('name', controls.inputs[0])
                options = [option for option in controls.selects[select_id] if option.get('value')]
                self.assertTrue(options)
                self.assertEqual({option['value'] for option in options}, {str(self.employee.pk)})
                self.assertEqual({option['data-matricule'] for option in options}, {'ABC-001'})
                self.assertEqual(controls.scripts.count('/static/matrix/js/operator-search.js'), 1)
                self.assertNotContains(response, self.forbidden.matricule)

    def test_readonly_training_edit_does_not_add_an_operator_search(self):
        record = self.employee.training_records.get()
        response = self.client.get(reverse('training_record_update', args=[record.pk]))
        self.assertEqual(response.status_code, 200)
        controls = SearchControls()
        controls.feed(response.content.decode())
        self.assertEqual(controls.inputs, [])
