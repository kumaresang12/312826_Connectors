"""
PII detector - Detect PII fields in response data
"""

import re
from typing import List, Dict, Any


class PIIDetector:
    """
    PII detector using regex patterns and DLP rules
    """
    
    # PII regex patterns
    EMAIL_PATTERN = re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b')
    PHONE_PATTERN = re.compile(r'(\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}')
    SSN_PATTERN = re.compile(r'\b\d{3}-\d{2}-\d{4}\b')
    CREDIT_CARD_PATTERN = re.compile(r'\b\d{4}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b')
    
    # PII field names (common field names to check)
    PII_FIELD_NAMES = [
        'email', 'phone', 'ssn', 'social_security_number',
        'credit_card', 'account_number', 'routing_number',
        'driver_license', 'passport', 'date_of_birth',
        'address', 'zip_code', 'postal_code',
    ]
    
    def detect_pii_fields(self, data: Dict[str, Any], tenant_id: str) -> List[str]:
        """
        Detect PII fields in response data
        
        Returns list of field names containing PII
        """
        # TODO: Implement PII detection
        # 1. Check field names against PII_FIELD_NAMES
        # 2. Check field values against regex patterns
        # 3. Use tenant-specific DLP rules if available
        # 4. Return list of PII field names
        
        pii_fields = []
        
        for key, value in data.items():
            if self._is_pii_field(key, value):
                pii_fields.append(key)
        
        return pii_fields
    
    def _is_pii_field(self, field_name: str, field_value: Any) -> bool:
        """
        Check if field contains PII
        """
        # Check field name
        if field_name.lower() in self.PII_FIELD_NAMES:
            return True
        
        # Check field value with regex patterns
        if isinstance(field_value, str):
            if self.EMAIL_PATTERN.search(field_value):
                return True
            if self.PHONE_PATTERN.search(field_value):
                return True
            if self.SSN_PATTERN.search(field_value):
                return True
            if self.CREDIT_CARD_PATTERN.search(field_value):
                return True
        
        return False

