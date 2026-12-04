from django.contrib.auth.base_user import BaseUserManager


class UserAccountManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, phone, full_name, password=None, **extra_fields):
        if not phone:
            raise ValueError('A phone number is required for an active account.')
        user = self.model(phone=phone, full_name=full_name, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, phone, full_name, password=None, **extra_fields):
        extra_fields.setdefault('role', 'ADMIN')
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        if extra_fields.get('role') != 'ADMIN':
            raise ValueError('A superuser must have the ADMIN role.')
        if not extra_fields.get('is_staff') or not extra_fields.get('is_superuser'):
            raise ValueError('A superuser must have is_staff and is_superuser enabled.')
        return self.create_user(phone, full_name, password, **extra_fields)
