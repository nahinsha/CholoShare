from pathlib import Path

import environ
from django.conf import settings
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from accounts.models import UserAccount
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory
from safety.models import EmergencyCompletionProposal, EmergencyCompletionProposalAction
from vehicles.models import Vehicle


class EmergencyCompletionProposalDatabaseTests(TransactionTestCase):
    reset_sequences = True

    def _fixture_teardown(self):
        # Stage 1 append-only protections stay enabled during tests. The isolated
        # Django test DB must temporarily disable only its TRUNCATE guards so the
        # runner can flush between cases; they are restored immediately after.
        guarded = [
            ('admin_audit_log', 'trg_t5_audit_truncate'),
            ('ride_status_history', 'trg_t5_history_truncate'),
            ('emergency_completion_proposal', 'trg_ecp_no_truncate'),
            ('emergency_completion_proposal_action', 'trg_ecpa_no_truncate'),
        ]
        with connection.cursor() as cursor:
            for table, trigger in guarded:
                cursor.execute(f'ALTER TABLE {table} DISABLE TRIGGER {trigger}')
        try:
            super()._fixture_teardown()
        finally:
            with connection.cursor() as cursor:
                for table, trigger in guarded:
                    cursor.execute(f'ALTER TABLE {table} ENABLE TRIGGER {trigger}')

    def setUp(self):
        self.driver = UserAccount.objects.create_user(
            phone='+8801700010001', full_name='Proposal Driver', password='local-test-pass-921!',
            role='DRIVER', gender='MALE',
        )
        self.passenger = UserAccount.objects.create_user(
            phone='+8801700010002', full_name='Proposal Passenger', password='local-test-pass-921!',
            role='PASSENGER', gender='FEMALE',
        )
        vehicle = Vehicle.objects.create(
            driver=self.driver, vehicle_type='PRIVATE_CAR', model_name='Test car',
            ac_type='AC', capacity=3,
        )
        with transaction.atomic():
            self.ride = RideRequest.objects.create(
                passenger=self.passenger, status='REQUESTED', seats=1,
                pickup_lat='23.780000', pickup_lng='90.410000',
                dest_lat='23.790000', dest_lng='90.420000',
                pickup_address='Test pickup', destination_address='Test destination',
                distance_m=1000, vehicle_preference='PRIVATE_CAR', ac_preference='AC',
                pool_preference='ANY', payment_method='CASH',
            )
            RideStatusHistory.objects.create(
                ride_request=self.ride, from_status=None, to_status='REQUESTED',
                actor_type='PASSENGER', changed_by=self.passenger,
            )
            self.pool = Pool.objects.create(
                vehicle_id=vehicle.id, driver_id=self.driver.id, status='OPEN',
                capacity_snapshot=3, seats_taken=1,
            )
            self.membership = PoolMembership.objects.create(
                pool=self.pool, ride_request=self.ride, seats=1,
                subtotal_poisha=4500, discount_poisha=0, final_poisha=4500,
            )
        self._transition('MATCHED', 'SYSTEM', None)
        self._transition('ACCEPTED', 'DRIVER', self.driver, pool_status='ACCEPTED')
        self._transition('DRIVER_ARRIVED', 'DRIVER', self.driver, pool_status='DRIVER_ARRIVED')
        self._transition('STARTED', 'DRIVER', self.driver, pool_status='STARTED')
        self._transition(
            'INTERRUPTED', 'DRIVER', self.driver, reason='Emergency interruption',
            pool_status='INTERRUPTED', interrupted_at=timezone.now(),
        )

    def _transition(self, new_status, actor_type, actor, reason=None, pool_status=None, **fields):
        with transaction.atomic():
            previous = RideRequest.objects.get(pk=self.ride.pk).status
            if new_status != 'INTERRUPTED':
                fields.setdefault('interrupted_at', None)
            if new_status in ('COMPLETED', 'CANCELLED'):
                fields.setdefault('ended_at', timezone.now())
            update = {'status': new_status, **fields}
            RideRequest.objects.filter(pk=self.ride.pk).update(**update)
            RideStatusHistory.objects.create(
                ride_request_id=self.ride.pk, pool_id=self.pool.pk,
                from_status=previous, to_status=new_status,
                actor_type=actor_type, changed_by=actor, reason=reason,
            )
            if pool_status:
                pool_update = {'status': pool_status}
                if pool_status in ('COMPLETED', 'CANCELLED', 'UNASSIGNED'):
                    pool_update.update(closed_at=timezone.now(), seats_taken=0)
                Pool.objects.filter(pk=self.pool.pk).update(**pool_update)
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')

    def _create_proposal(self):
        with transaction.atomic():
            proposal = EmergencyCompletionProposal.objects.create(
                pool_id=self.pool.pk, ride_request_id=self.ride.pk,
                driver_id=self.driver.pk,
            )
            EmergencyCompletionProposalAction.objects.create(
                proposal=proposal, action_sequence=1, action_type='PROPOSED',
                actor_type='DRIVER', actor_user=self.driver,
            )
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')
        return EmergencyCompletionProposal.objects.get(pk=proposal.pk)

    def test_system_closure_is_atomic_and_records_exact_actor_and_reason(self):
        proposal = self._create_proposal()
        self._transition('STARTED', 'DRIVER', self.driver, pool_status='STARTED')
        proposal.refresh_from_db()
        action = proposal.actions.get(action_type='SYSTEM_CLOSED')
        self.assertEqual(proposal.status, 'SYSTEM_CLOSED')
        self.assertEqual(proposal.closed_by_type, 'SYSTEM')
        self.assertIsNone(proposal.closed_by_user_id)
        self.assertEqual(proposal.close_reason_code, 'RIDE_STATE_CHANGED')
        self.assertEqual(action.actor_type, 'SYSTEM')
        self.assertIsNone(action.actor_user_id)
        self.assertEqual(action.reason_code, 'RIDE_STATE_CHANGED')
        self.assertEqual(proposal.closed_at, action.created_at)

    def test_passenger_confirmation_projection_and_history_are_consistent(self):
        proposal = self._create_proposal()
        stamp = timezone.now()
        with transaction.atomic():
            EmergencyCompletionProposal.objects.filter(pk=proposal.pk).update(
                status='CONFIRMED', closed_at=stamp, closed_by_type='PASSENGER',
                closed_by_user_id=self.passenger.pk,
            )
            EmergencyCompletionProposalAction.objects.create(
                proposal_id=proposal.pk, action_sequence=2,
                action_type='PASSENGER_CONFIRMED', actor_type='PASSENGER',
                actor_user=self.passenger, created_at=stamp,
            )
            RideRequest.objects.filter(pk=self.ride.pk).update(
                status='COMPLETED', interrupted_at=None, ended_at=stamp,
            )
            RideStatusHistory.objects.create(
                ride_request_id=self.ride.pk, pool_id=self.pool.pk,
                from_status='INTERRUPTED', to_status='COMPLETED',
                actor_type='PASSENGER', changed_by=self.passenger,
            )
            PoolMembership.objects.filter(pk=self.membership.pk).update(
                closed_at=stamp, close_reason='COMPLETED',
            )
            Pool.objects.filter(pk=self.pool.pk).update(
                status='COMPLETED', closed_at=stamp, seats_taken=0,
            )
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, 'CONFIRMED')
        self.assertEqual(proposal.closed_by_user_id, self.passenger.pk)
        self.assertEqual(proposal.actions.count(), 2)

    def test_multiple_historical_proposals_allowed_but_only_one_pending(self):
        first = self._create_proposal()
        stamp = timezone.now()
        with transaction.atomic():
            EmergencyCompletionProposal.objects.filter(pk=first.pk).update(
                status='WITHDRAWN', closed_at=stamp, closed_by_type='DRIVER',
                closed_by_user_id=self.driver.pk,
            )
            EmergencyCompletionProposalAction.objects.create(
                proposal_id=first.pk, action_sequence=2, action_type='DRIVER_WITHDREW',
                actor_type='DRIVER', actor_user=self.driver, created_at=stamp,
            )
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')
        second = self._create_proposal()
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(EmergencyCompletionProposal.objects.filter(
            ride_request_id=self.ride.pk, status='PENDING',
        ).count(), 1)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EmergencyCompletionProposal.objects.create(
                    pool_id=self.pool.pk, ride_request_id=self.ride.pk,
                    driver_id=self.driver.pk,
                )

    def test_missing_initial_action_fails_deferred_consistency(self):
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                EmergencyCompletionProposal.objects.create(
                    pool_id=self.pool.pk, ride_request_id=self.ride.pk,
                    driver_id=self.driver.pk,
                )
                with connection.cursor() as cursor:
                    cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')

    def test_wrong_action_actor_and_duplicate_terminal_are_rejected(self):
        proposal = self._create_proposal()
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                EmergencyCompletionProposalAction.objects.create(
                    proposal_id=proposal.pk, action_sequence=2,
                    action_type='DRIVER_WITHDREW', actor_type='DRIVER',
                    actor_user=self.passenger,
                )
        stamp = timezone.now()
        with transaction.atomic():
            EmergencyCompletionProposal.objects.filter(pk=proposal.pk).update(
                status='WITHDRAWN', closed_at=stamp, closed_by_type='DRIVER',
                closed_by_user_id=self.driver.pk,
            )
            EmergencyCompletionProposalAction.objects.create(
                proposal_id=proposal.pk, action_sequence=2, action_type='DRIVER_WITHDREW',
                actor_type='DRIVER', actor_user=self.driver, created_at=stamp,
            )
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EmergencyCompletionProposalAction.objects.create(
                    proposal_id=proposal.pk, action_sequence=3,
                    action_type='SYSTEM_CLOSED', actor_type='SYSTEM',
                    actor_user=None, reason_code='RIDE_STATE_CHANGED',
                )
        action = proposal.actions.get(action_type='DRIVER_WITHDREW')
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                EmergencyCompletionProposalAction.objects.filter(pk=action.pk).update(reason_code='changed')
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                EmergencyCompletionProposalAction.objects.filter(pk=action.pk).delete()
        with self.assertRaises(DatabaseError):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute('TRUNCATE emergency_completion_proposal_action')

    def test_foreign_keys_are_restrict_and_runtime_grants_are_least_privilege(self):
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT conname, confdeltype FROM pg_constraint
                     WHERE conrelid IN ('emergency_completion_proposal'::regclass,
                                        'emergency_completion_proposal_action'::regclass)
                       AND contype = 'f'"""
            )
            fks = cursor.fetchall()
            self.assertGreaterEqual(len(fks), 5)
            self.assertTrue(all(delete_type == 'r' for _, delete_type in fks), fks)
            cursor.execute('SELECT current_user')
            cursor.fetchone()
            env = environ.Env()
            env.read_env(Path(settings.PROJECT_ROOT) / '.env')
            runtime_user = env('DB_APP_USER')
            cursor.execute(
                """SELECT has_table_privilege(%s, 'emergency_completion_proposal_action', 'UPDATE'),
                          has_table_privilege(%s, 'emergency_completion_proposal_action', 'DELETE'),
                          has_table_privilege(%s, 'emergency_completion_proposal', 'UPDATE')""",
                [runtime_user, runtime_user, runtime_user],
            )
            action_update, action_delete, proposal_update = cursor.fetchone()
            self.assertFalse(action_update)
            self.assertFalse(action_delete)
            self.assertTrue(proposal_update)
